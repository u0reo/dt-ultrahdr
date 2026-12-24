#!/usr/bin/env python3
# dt-ultrahdr.py - RAW (Sony ARW など) -> Ultra HDR JPEG / sRGB JPEG / HDR10 PNG
#
# dt-ultrahdr.sh の単一ファイル Python 版。shell は使わず、darktable-cli と
# ultrahdr_app だけを外部コマンドとして呼び出す。
#
# 処理の流れ:
#   darktable-cli (最小構成のシーンリニア現像、Lensfun または内蔵補正、
#                  リニア Display P3 の PFM を出力)
#   -> 露出補正、ローカルトーン補正、彩度、S カーブ、
#      SDR 用の有理関数ハイライトショルダー、PQ RGBA1010102 の HDR raw、
#      SDR ベース JPEG、HDR10 用 16bit PQ / BT.2020 PNG を生成
#   -> libultrahdr の ultrahdr_app (JPEG + ゲインマップ + ISO 21496-1 / hdrgm)
#
# 必要なもの: darktable-cli、python3 (numpy + Pillow)、
#             ultrahdr 出力時は ultrahdr_app、クロップ/露出補正の読み取り、
#             EXIF のコピー、LENS_PROFILE のレンズ名指定には exiftool。

from __future__ import annotations

import base64
import errno
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from types import SimpleNamespace

try:
    import numpy as np
    from PIL import Image
except ImportError as exc:
    print("%s: エラー: numpy と Pillow が必要です "
          "(例: apt install python3-numpy python3-pil): %s"
          % (os.path.basename(sys.argv[0]), exc), file=sys.stderr)
    raise SystemExit(1)

try:
    BILINEAR = Image.Resampling.BILINEAR
    BICUBIC = Image.Resampling.BICUBIC
except AttributeError:  # 古い Pillow
    BILINEAR = Image.BILINEAR
    BICUBIC = Image.BICUBIC

Image.MAX_IMAGE_PIXELS = None

PROG = os.path.basename(sys.argv[0])

# ---------------------------------------------------------------- ICC / XMP
# LinearP3.icc: darktable の PFM 出力用 (マトリクス/TRC リニア Display P3)
ICC_LINEAR_P3_B64 = """AAACbGxjbXMCQAAAbW50clJHQiBYWVogB+oADAAUAAgALAAhYWNzcEFQUEwAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAPbWAAEAAAAA0y1sY21zAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAALZGVzYwAAAQgAAACQY3BydAAAAZgAAAAhd3RwdAAAAbwAAAAUY2hh
ZAAAAdAAAAAsclhZWgAAAfwAAAAUYlhZWgAAAhAAAAAUZ1hZWgAAAiQAAAAUclRSQwAAAjgAAAAO
Z1RSQwAAAjgAAAAOYlRSQwAAAjgAAAAOY2hybQAAAkgAAAAkZGVzYwAAAAAAAAASTGluZWFyIERp
c3BsYXkgUDMAAAAAAAAAABIATABpAG4AZQBhAHIAIABEAGkAcwBwAGwAYQB5ACAAUAAzAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAdGV4dAAAAABObyBjb3B5cmlnaHQsIHVzZSBmcmVlbHkAAAAAWFlaIAAAAAAAAPbW
AAEAAAAA0y1zZjMyAAAAAAABDEIAAAXe///zJQAAB5MAAP2Q///7of///aIAAAPcAADAblhZWiAA
AAAAAACD3wAAPb////+7WFlaIAAAAAAAACg4AAARCwAAyLlYWVogAAAAAAAASr8AALE3AAAKuWN1
cnYAAAAAAAAAAQEAAABjaHJtAAAAAAADAAAAAK4UAABR7AAAQ9cAALCkAAAmZgAAD1w="""

# TestP3.icc: Ultra HDR ベース JPEG 用 (sRGB TRC 付き Display P3)
ICC_TEST_P3_B64 = """AAACRGxjbXMEMAAAbW50clJHQiBYWVogB+oADAAUAAgAMAAJYWNzcEFQUEwAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAPbWAAEAAAAA0y1sY21zAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAALZGVzYwAAAQgAAAAwY3BydAAAATgAAABMd3RwdAAAAYQAAAAUY2hh
ZAAAAZgAAAAsclhZWgAAAcQAAAAUYlhZWgAAAdgAAAAUZ1hZWgAAAewAAAAUclRSQwAAAgAAAAAg
Z1RSQwAAAgAAAAAgYlRSQwAAAgAAAAAgY2hybQAAAiAAAAAkbWx1YwAAAAAAAAABAAAADGVuVVMA
AAAUAAAAHABEAGkAcwBwAGwAYQB5ACAAUAAzbWx1YwAAAAAAAAABAAAADGVuVVMAAAAwAAAAHABO
AG8AIABjAG8AcAB5AHIAaQBnAGgAdAAsACAAdQBzAGUAIABmAHIAZQBlAGwAeVhZWiAAAAAAAAD2
1gABAAAAANMtc2YzMgAAAAAAAQxCAAAF3v//8yUAAAeTAAD9kP//+6H///2iAAAD3AAAwG5YWVog
AAAAAAAAg98AAD2/////u1hZWiAAAAAAAAAoOAAAEQsAAMi5WFlaIAAAAAAAAEq/AACxNwAACrlw
YXJhAAAAAAADAAAAAmZmAADypwAADVkAABPQAAAKW2Nocm0AAAAAAAMAAAAArhQAAFHsAABD1wAA
sKQAACZmAAAPXA=="""

# SmallSRGB.icc: sRGB SDR JPEG 用の小さな sRGB プロファイル
ICC_SMALL_SRGB_B64 = """AAAiRGxjbXMCEAAAbW50clJHQiBYWVogB+oADAAUAAgANAArYWNzcEFQUEwAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAPbWAAEAAAAA0y1sY21zAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAALZGVzYwAAAQgAAABsY3BydAAAAXQAAAAhd3RwdAAAAZgAAAAUY2hh
ZAAAAawAAAAsclhZWgAAAdgAAAAUYlhZWgAAAewAAAAUZ1hZWgAAAgAAAAAUclRSQwAAAhQAACAM
Z1RSQwAAAhQAACAMYlRSQwAAAhQAACAMY2hybQAAIiAAAAAkZGVzYwAAAAAAAAAFc1JHQgAAAAAA
AAAABQBzAFIARwBCAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAdGV4dAAAAABObyBjb3B5cmlnaHQsIHVzZSBm
cmVlbHkAAAAAWFlaIAAAAAAAAPbWAAEAAAAA0y1zZjMyAAAAAAABDEIAAAXe///zJQAAB5MAAP2Q
///7of///aIAAAPcAADAblhZWiAAAAAAAABvoAAAOPUAAAOQWFlaIAAAAAAAACSfAAAPhAAAtsNY
WVogAAAAAAAAYpcAALeHAAAY2WN1cnYAAAAAAAAQAAAAAAEAAgAEAAUABgAHAAkACgALAAwADgAP
ABAAEQATABQAFQAWABgAGQAaABsAHAAeAB8AIAAhACMAJAAlACYAKAApACoAKwAtAC4ALwAwADIA
MwA0ADUANwA4ADkAOgA7AD0APgA/AEAAQgBDAEQARQBHAEgASQBKAEwATQBOAE8AUQBSAFMAVABV
AFcAWABZAFoAXABdAF4AXwBhAGIAYwBkAGYAZwBoAGkAawBsAG0AbgBvAHEAcgBzAHQAdgB3AHgA
eQB7AHwAfQB+AIAAgQCCAIMAhQCGAIcAiACJAIsAjACNAI4AkACRAJIAkwCVAJYAlwCYAJoAmwCc
AJ0AnwCgAKEAogCkAKUApgCnAKgAqgCrAKwArQCvALAAsQCyALQAtQC2ALcAuQC6ALsAvAC+AL8A
wADBAMIAxADFAMYAxwDJAMoAywDMAM4AzwDQANEA0wDUANUA1wDYANkA2gDcAN0A3gDgAOEA4gDk
AOUA5gDoAOkA6gDsAO0A7wDwAPEA8wD0APYA9wD4APoA+wD9AP4A/wEBAQIBBAEFAQcBCAEKAQsB
DQEOAQ8BEQESARQBFQEXARgBGgEbAR0BHwEgASIBIwElASYBKAEpASsBLQEuATABMQEzATQBNgE4
ATkBOwE8AT4BQAFBAUMBRQFGAUgBSgFLAU0BTwFQAVIBVAFVAVcBWQFaAVwBXgFgAWEBYwFlAWcB
aAFqAWwBbgFvAXEBcwF1AXYBeAF6AXwBfgF/AYEBgwGFAYcBiQGKAYwBjgGQAZIBlAGWAZcBmQGb
AZ0BnwGhAaMBpQGnAakBqwGsAa4BsAGyAbQBtgG4AboBvAG+AcABwgHEAcYByAHKAcwBzgHQAdIB
1AHWAdgB2gHcAd4B4QHjAeUB5wHpAesB7QHvAfEB8wH1AfgB+gH8Af4CAAICAgQCBwIJAgsCDQIP
AhICFAIWAhgCGgIdAh8CIQIjAiUCKAIqAiwCLgIxAjMCNQI4AjoCPAI+AkECQwJFAkgCSgJMAk8C
UQJTAlYCWAJaAl0CXwJhAmQCZgJpAmsCbQJwAnICdQJ3AnkCfAJ+AoECgwKGAogCiwKNApACkgKV
ApcCmgKcAp8CoQKkAqYCqQKrAq4CsAKzArUCuAK7Ar0CwALCAsUCyALKAs0CzwLSAtUC1wLaAt0C
3wLiAuQC5wLqAuwC7wLyAvUC9wL6Av0C/wMCAwUDCAMKAw0DEAMTAxUDGAMbAx4DIAMjAyYDKQMs
Ay4DMQM0AzcDOgM9Az8DQgNFA0gDSwNOA1EDVANWA1kDXANfA2IDZQNoA2sDbgNxA3QDdwN6A30D
gAOCA4UDiAOLA44DkQOUA5gDmwOeA6EDpAOnA6oDrQOwA7MDtgO5A7wDvwPCA8UDyQPMA88D0gPV
A9gD2wPfA+ID5QPoA+sD7gPyA/UD+AP7A/4EAgQFBAgECwQPBBIEFQQYBBwEHwQiBCUEKQQsBC8E
MwQ2BDkEPQRABEMERwRKBE0EUQRUBFcEWwReBGIEZQRoBGwEbwRzBHYEeQR9BIAEhASHBIsEjgSS
BJUEmQScBKAEowSnBKoErgSxBLUEuAS8BL8EwwTGBMoEzgTRBNUE2ATcBOAE4wTnBOoE7gTyBPUE
+QT9BQAFBAUIBQsFDwUTBRYFGgUeBSIFJQUpBS0FMQU0BTgFPAVABUMFRwVLBU8FUgVWBVoFXgVi
BWYFaQVtBXEFdQV5BX0FgQWEBYgFjAWQBZQFmAWcBaAFpAWoBawFrwWzBbcFuwW/BcMFxwXLBc8F
0wXXBdsF3wXjBecF6wXvBfQF+AX8BgAGBAYIBgwGEAYUBhgGHAYhBiUGKQYtBjEGNQY5Bj4GQgZG
BkoGTgZTBlcGWwZfBmMGaAZsBnAGdAZ5Bn0GgQaFBooGjgaSBpcGmwafBqQGqAasBrEGtQa5Br4G
wgbGBssGzwbUBtgG3AbhBuUG6gbuBvIG9wb7BwAHBAcJBw0HEgcWBxsHHwckBygHLQcxBzYHOgc/
B0MHSAdNB1EHVgdaB18HYwdoB20HcQd2B3sHfweEB4kHjQeSB5cHmwegB6UHqQeuB7MHtwe8B8EH
xgfKB88H1AfZB90H4gfnB+wH8Qf1B/oH/wgECAkIDQgSCBcIHAghCCYIKwgvCDQIOQg+CEMISAhN
CFIIVwhcCGEIZghrCHAIdQh6CH8IhAiJCI4IkwiYCJ0IoginCKwIsQi2CLsIwAjFCMoIzwjUCNkI
3wjkCOkI7gjzCPgI/QkDCQgJDQkSCRcJHQkiCScJLAkxCTcJPAlBCUYJTAlRCVYJWwlhCWYJawlx
CXYJewmBCYYJiwmRCZYJmwmhCaYJqwmxCbYJvAnBCcYJzAnRCdcJ3AniCecJ7QnyCfgJ/QoCCggK
DQoTChkKHgokCikKLwo0CjoKPwpFCkoKUApWClsKYQpmCmwKcgp3Cn0KgwqICo4KlAqZCp8KpQqq
CrAKtgq8CsEKxwrNCtMK2AreCuQK6grvCvUK+wsBCwcLDAsSCxgLHgskCyoLLws1CzsLQQtHC00L
UwtZC18LZAtqC3ALdgt8C4ILiAuOC5QLmgugC6YLrAuyC7gLvgvEC8oL0AvWC9wL4gvpC+8L9Qv7
DAEMBwwNDBMMGQwgDCYMLAwyDDgMPgxFDEsMUQxXDF0MZAxqDHAMdgx9DIMMiQyPDJYMnAyiDKgM
rwy1DLsMwgzIDM4M1QzbDOEM6AzuDPUM+w0BDQgNDg0VDRsNIQ0oDS4NNQ07DUINSA1PDVUNXA1i
DWkNbw12DXwNgw2JDZANlg2dDaQNqg2xDbcNvg3FDcsN0g3ZDd8N5g3sDfMN+g4BDgcODg4VDhsO
Ig4pDi8ONg49DkQOSg5RDlgOXw5mDmwOcw56DoEOiA6ODpUOnA6jDqoOsQ64Dr4OxQ7MDtMO2g7h
DugO7w72Dv0PBA8LDxIPGQ8gDycPLg81DzwPQw9KD1EPWA9fD2YPbQ90D3sPgg+JD5APmA+fD6YP
rQ+0D7sPwg/KD9EP2A/fD+YP7Q/1D/wQAxAKEBIQGRAgECcQLxA2ED0QRBBMEFMQWhBiEGkQcBB4
EH8QhhCOEJUQnRCkEKsQsxC6EMIQyRDQENgQ3xDnEO4Q9hD9EQURDBEUERsRIxEqETIRORFBEUgR
UBFXEV8RZxFuEXYRfRGFEY0RlBGcEaQRqxGzEbsRwhHKEdIR2RHhEekR8BH4EgASCBIPEhcSHxIn
Ei4SNhI+EkYSThJVEl0SZRJtEnUSfRKEEowSlBKcEqQSrBK0ErwSxBLMEtQS2xLjEusS8xL7EwMT
CxMTExsTIxMrEzMTOxNEE0wTVBNcE2QTbBN0E3wThBOME5QTnROlE60TtRO9E8UTzRPWE94T5hPu
E/YT/xQHFA8UFxQgFCgUMBQ4FEEUSRRRFFoUYhRqFHMUexSDFIwUlBScFKUUrRS2FL4UxhTPFNcU
4BToFPEU+RUBFQoVEhUbFSMVLBU0FT0VRRVOFVcVXxVoFXAVeRWBFYoVkxWbFaQVrBW1Fb4VxhXP
FdgV4BXpFfIV+hYDFgwWFBYdFiYWLxY3FkAWSRZSFloWYxZsFnUWfhaGFo8WmBahFqoWsxa7FsQW
zRbWFt8W6BbxFvoXAxcMFxQXHRcmFy8XOBdBF0oXUxdcF2UXbhd3F4AXiReSF5wXpReuF7cXwBfJ
F9IX2xfkF+0X9xgAGAkYEhgbGCQYLhg3GEAYSRhSGFwYZRhuGHcYgRiKGJMYnBimGK8YuBjCGMsY
1BjeGOcY8Bj6GQMZDBkWGR8ZKRkyGTsZRRlOGVgZYRlrGXQZfhmHGZEZmhmkGa0ZtxnAGcoZ0xnd
GeYZ8Bn6GgMaDRoWGiAaKhozGj0aRhpQGloaYxptGncagRqKGpQanhqnGrEauxrFGs4a2BriGuwa
9Rr/GwkbExsdGycbMBs6G0QbThtYG2IbbBt1G38biRuTG50bpxuxG7sbxRvPG9kb4xvtG/ccARwL
HBUcHxwpHDMcPRxHHFEcWxxlHHAcehyEHI4cmByiHKwcthzBHMsc1RzfHOkc9Bz+HQgdEh0cHScd
MR07HUUdUB1aHWQdbx15HYMdjh2YHaIdrR23HcEdzB3WHeEd6x31HgAeCh4VHh8eKh40Hj4eSR5T
Hl4eaB5zHn0eiB6THp0eqB6yHr0exx7SHtwe5x7yHvwfBx8SHxwfJx8yHzwfRx9SH1wfZx9yH3wf
hx+SH50fpx+yH70fyB/SH90f6B/zH/4gCCATIB4gKSA0ID8gSiBUIF8gaiB1IIAgiyCWIKEgrCC3
IMIgzSDYIOMg7iD5IQQhDyEaISUhMCE7IUYhUSFcIWchciF+IYkhlCGfIaohtSHAIcwh1yHiIe0h
+CIEIg8iGiIlIjAiPCJHIlIiXiJpInQifyKLIpYioSKtIrgiwyLPItoi5iLxIvwjCCMTIx8jKiM1
I0EjTCNYI2MjbyN6I4YjkSOdI6gjtCO/I8sj1iPiI+4j+SQFJBAkHCQoJDMkPyRLJFYkYiRuJHkk
hSSRJJwkqCS0JL8kyyTXJOMk7iT6JQYlEiUeJSklNSVBJU0lWSVlJXAlfCWIJZQloCWsJbglxCXQ
Jdwl5yXzJf8mCyYXJiMmLyY7JkcmUyZfJmsmdyaEJpAmnCaoJrQmwCbMJtgm5CbwJv0nCScVJyEn
LSc5J0YnUideJ2ondieDJ48nmyenJ7QnwCfMJ9kn5SfxJ/0oCigWKCMoLyg7KEgoVChgKG0oeSiG
KJIoniirKLcoxCjQKN0o6Sj2KQIpDykbKSgpNClBKU0pWilnKXMpgCmMKZkppimyKb8pzCnYKeUp
8Sn+KgsqGCokKjEqPipKKlcqZCpxKn0qiiqXKqQqsSq9Ksoq1yrkKvEq/isKKxcrJCsxKz4rSytY
K2Urcit/K4wrmSulK7IrvyvMK9kr5ivzLAEsDiwbLCgsNSxCLE8sXCxpLHYsgyyQLJ4sqyy4LMUs
0izfLO0s+i0HLRQtIS0vLTwtSS1WLWQtcS1+LYstmS2mLbMtwS3OLdst6S32LgQuES4eLiwuOS5H
LlQuYS5vLnwuii6XLqUusi7ALs0u2y7oLvYvAy8RLx4vLC86L0cvVS9iL3Avfi+LL5kvpy+0L8Iv
0C/dL+sv+TAGMBQwIjAvMD0wSzBZMGcwdDCCMJAwnjCsMLkwxzDVMOMw8TD/MQ0xGjEoMTYxRDFS
MWAxbjF8MYoxmDGmMbQxwjHQMd4x7DH6MggyFjIkMjIyQDJOMlwyajJ5MocylTKjMrEyvzLNMtwy
6jL4MwYzFDMjMzEzPzNNM1wzajN4M4YzlTOjM7EzwDPOM9wz6zP5NAc0FjQkNDM0QTRPNF40bDR7
NIk0mDSmNLU0wzTSNOA07zT9NQw1GjUpNTc1RjVUNWM1cjWANY81nTWsNbs1yTXYNec19TYENhM2
ITYwNj82TjZcNms2ejaJNpc2pja1NsQ20zbhNvA2/zcONx03LDc7N0k3WDdnN3Y3hTeUN6M3sjfB
N9A33zfuN/04DDgbOCo4OThIOFc4Zjh1OIQ4kziiOLE4wTjQON847jj9OQw5GzkrOTo5STlYOWc5
dzmGOZU5pDm0OcM50jnhOfE6ADoPOh86Ljo9Ok06XDprOns6ijqaOqk6uDrIOtc65zr2OwY7FTsl
OzQ7RDtTO2M7cjuCO5E7oTuwO8A70DvfO+87/jwOPB48LTw9PE08XDxsPHw8izybPKs8ujzKPNo8
6jz5PQk9GT0pPTk9SD1YPWg9eD2IPZg9pz23Pcc91z3nPfc+Bz4XPic+Nz5HPlc+Zz53Poc+lz6n
Prc+xz7XPuc+9z8HPxc/Jz83P0c/Vz9nP3g/iD+YP6g/uD/IP9k/6T/5QAlAGUAqQDpASkBaQGtA
e0CLQJxArEC8QM1A3UDtQP5BDkEeQS9BP0FPQWBBcEGBQZFBokGyQcNB00HkQfRCBUIVQiZCNkJH
QldCaEJ4QolCmkKqQrtCy0LcQu1C/UMOQx9DL0NAQ1FDYUNyQ4NDlEOkQ7VDxkPXQ+dD+EQJRBpE
K0Q7RExEXURuRH9EkEShRLJEwkTTRORE9UUGRRdFKEU5RUpFW0VsRX1FjkWfRbBFwUXSReNF9EYF
RhdGKEY5RkpGW0ZsRn1Gj0agRrFGwkbTRuRG9kcHRxhHKUc7R0xHXUduR4BHkUeiR7RHxUfWR+hH
+UgKSBxILUg/SFBIYUhzSIRIlkinSLlIykjcSO1I/0kQSSJJM0lFSVZJaEl6SYtJnUmuScBJ0knj
SfVKBkoYSipKO0pNSl9KcUqCSpRKpkq3SslK20rtSv9LEEsiSzRLRktYS2lLe0uNS59LsUvDS9VL
50v5TApMHEwuTEBMUkxkTHZMiEyaTKxMvkzQTOJM9E0GTRlNK009TU9NYU1zTYVNl02pTbxNzk3g
TfJOBE4XTilOO05NTl9Ock6ETpZOqU67Ts1O307yTwRPFk8pTztPTk9gT3JPhU+XT6pPvE/OT+FP
81AGUBhQK1A9UFBQYlB1UIdQmlCtUL9Q0lDkUPdRCVEcUS9RQVFUUWdReVGMUZ9RsVHEUddR6VH8
Ug9SIlI0UkdSWlJtUoBSklKlUrhSy1LeUvFTBFMWUylTPFNPU2JTdVOIU5tTrlPBU9RT51P6VA1U
IFQzVEZUWVRsVH9UklSlVLhUy1TeVPJVBVUYVStVPlVRVWVVeFWLVZ5VsVXFVdhV61X+VhJWJVY4
VktWX1ZyVoVWmVasVr9W01bmVvpXDVcgVzRXR1dbV25XgleVV6lXvFfQV+NX91gKWB5YMVhFWFhY
bFiAWJNYp1i6WM5Y4lj1WQlZHVkwWURZWFlrWX9Zk1mnWbpZzlniWfZaCVodWjFaRVpZWmxagFqU
WqhavFrQWuRa+FsLWx9bM1tHW1tbb1uDW5dbq1u/W9Nb51v7XA9cI1w3XEtcYFx0XIhcnFywXMRc
2FzsXQFdFV0pXT1dUV1lXXpdjl2iXbZdy13fXfNeCF4cXjBeRF5ZXm1egl6WXqpev17TXude/F8Q
XyVfOV9OX2Jfd1+LX6BftF/JX91f8mAGYBtgL2BEYFhgbWCCYJZgq2C/YNRg6WD9YRJhJ2E7YVBh
ZWF6YY5ho2G4Yc1h4WH2YgtiIGI1YkliXmJzYohinWKyYsdi22LwYwVjGmMvY0RjWWNuY4NjmGOt
Y8Jj12PsZAFkFmQrZEBkVWRqZH9klWSqZL9k1GTpZP5lE2UpZT5lU2VoZX1lk2WoZb1l0mXoZf1m
EmYnZj1mUmZnZn1mkmanZr1m0mboZv1nEmcoZz1nU2doZ35nk2epZ75n1GfpZ/9oFGgqaD9oVWhq
aIBolmiraMFo1mjsaQJpF2ktaUNpWGluaYRpmWmvacVp22nwagZqHGoyakhqXWpzaolqn2q1aspq
4Gr2awxrIms4a05rZGt6a5Brpmu8a9Jr6Gv+bBRsKmxAbFZsbGyCbJhsrmzEbNps8G0GbRxtM21J
bV9tdW2LbaFtuG3ObeRt+m4RbiduPW5TbmpugG6Wbq1uw27ZbvBvBm8cbzNvSW9gb3ZvjG+jb7lv
0G/mb/1wE3AqcEBwV3BtcIRwmnCxcMdw3nD0cQtxInE4cU9xZnF8cZNxqnHAcddx7nIEchtyMnJI
cl9ydnKNcqRyunLRcuhy/3MWcyxzQ3Nac3FziHOfc7ZzzXPkc/p0EXQodD90VnRtdIR0m3SydMl0
4HT3dQ51JnU9dVR1a3WCdZl1sHXHdd519nYNdiR2O3ZSdmp2gXaYdq92x3bedvV3DHckdzt3Undq
d4F3mHewd8d33nf2eA14JXg8eFR4a3iCeJp4sXjJeOB4+HkPeSd5PnlWeW55hXmdebR5zHnjeft6
E3oqekJ6Wnpxeol6oXq4etB66HsAexd7L3tHe197dnuOe6Z7vnvWe+58BXwdfDV8TXxlfH18lXyt
fMV83Hz0fQx9JH08fVR9bH2EfZx9tH3NfeV9/X4Vfi1+RX5dfnV+jX6lfr5+1n7ufwZ/Hn83f09/
Z39/f5d/sH/If+B/+YARgCmAQYBagHKAioCjgLuA1IDsgQSBHYE1gU6BZoF/gZeBsIHIgeGB+YIS
giqCQ4JbgnSCjIKlgr6C1oLvgweDIIM5g1GDaoODg5uDtIPNg+WD/oQXhDCESIRhhHqEk4SshMSE
3YT2hQ+FKIVBhVqFcoWLhaSFvYXWhe+GCIYhhjqGU4ZshoWGnoa3htCG6YcChxuHNIdNh2eHgIeZ
h7KHy4fkh/2IF4gwiEmIYoh7iJWIrojHiOCI+okTiSyJRolfiXiJkYmricSJ3on3ihCKKopDil2K
doqPiqmKworcivWLD4soi0KLW4t1i46LqIvCi9uL9YwOjCiMQoxbjHWMj4yojMKM3Iz1jQ+NKY1C
jVyNdo2QjamNw43djfeOEY4rjkSOXo54jpKOrI7GjuCO+o8Tjy2PR49hj3uPlY+vj8mP44/9kBeQ
MZBLkGWQf5CakLSQzpDokQKRHJE2kVCRa5GFkZ+RuZHTke6SCJIikjySV5JxkouSppLAktqS9JMP
kymTRJNek3iTk5Otk8iT4pP8lBeUMZRMlGaUgZSblLaU0JTrlQWVIJU7lVWVcJWKlaWVwJXalfWW
D5YqlkWWX5Z6lpWWsJbKluWXAJcblzWXUJdrl4aXoZe7l9aX8ZgMmCeYQphdmHeYkpitmMiY45j+
mRmZNJlPmWqZhZmgmbuZ1pnxmgyaJ5pCml6aeZqUmq+ayprlmwCbHJs3m1KbbZuIm6Sbv5vam/Wc
EZwsnEecY5x+nJmctZzQnOudB50inT2dWZ10nZCdq53GneKd/Z4ZnjSeUJ5rnoeeop6+ntqe9Z8R
nyyfSJ9jn3+fm5+2n9Kf7qAJoCWgQaBcoHiglKCwoMug56EDoR+hOqFWoXKhjqGqocah4aH9ohmi
NaJRom2iiaKlosGi3aL5oxWjMaNNo2mjhaOho72j2aP1pBGkLaRJpGWkgaSepLqk1qTypQ6lKqVH
pWOlf6Wbpbil1KXwpgymKaZFpmGmfqaapram06bvpwunKKdEp2CnfaeZp7an0qfvqAuoKKhEqGGo
faiaqLao06jvqQypKalFqWKpfqmbqbip1Knxqg6qKqpHqmSqgKqdqrqq16rzqxCrLatKq2erg6ug
q72r2qv3rBSsMKxNrGqsh6ykrMGs3qz7rRitNa1SrW+tjK2prcat464Arh2uOq5XrnSukq6vrsyu
6a8GryOvQK9er3uvmK+1r9Ov8LANsCqwSLBlsIKwn7C9sNqw97EVsTKxULFtsYqxqLHFseOyALIe
sjuyWbJ2spSysbLPsuyzCrMns0WzYrOAs56zu7PZs/a0FLQytE+0bbSLtKi0xrTktQK1H7U9tVu1
ebWWtbS10rXwtg62LLZJtme2hbajtsG237b9txu3ObdXt3W3k7ext8+37bgLuCm4R7hluIO4obi/
uN24+7kZuTi5Vrl0uZK5sLnOue26C7opuke6ZrqEuqK6wLrfuv27G7s6u1i7druVu7O70bvwvA68
LbxLvGq8iLymvMW8470CvSC9P71dvXy9m725vdi99r4VvjO+Ur5xvo++rr7Nvuu/Cr8pv0e/Zr+F
v6S/wr/hwADAH8A+wFzAe8CawLnA2MD3wRXBNMFTwXLBkcGwwc/B7sINwizCS8JqwonCqMLHwubD
BcMkw0PDYsOBw6DDwMPfw/7EHcQ8xFvEe8SaxLnE2MT3xRfFNsVVxXXFlMWzxdLF8sYRxjDGUMZv
xo/GrsbNxu3HDMcsx0vHa8eKx6rHycfpyAjIKMhHyGfIhsimyMXI5ckFySTJRMlkyYPJo8nDyeLK
AsoiykHKYcqByqHKwMrgywDLIMtAy1/Lf8ufy7/L38v/zB/MP8xezH7Mnsy+zN7M/s0ezT7NXs1+
zZ7Nvs3ezf7OH84/zl/Of86fzr/O387/zyDPQM9gz4DPoM/Bz+HQAdAh0ELQYtCC0KLQw9Dj0QPR
JNFE0WXRhdGl0cbR5tIH0ifSR9Jo0ojSqdLJ0urTCtMr00zTbNON063TztPu1A/UMNRQ1HHUktSy
1NPU9NUU1TXVVtV31ZfVuNXZ1frWGtY71lzWfdae1r/W39cA1yHXQtdj14TXpdfG1+fYCNgp2ErY
a9iM2K3Yztjv2RDZMdlS2XPZlNm12dbZ+NoZ2jraW9p82p7av9rg2wHbIttE22Xbhtuo28nb6twL
3C3cTtxv3JHcstzU3PXdFt043Vnde92c3b7d394B3iLeRN5l3ofeqN7K3uzfDd8v31Dfct+U37Xf
19/54BrgPOBe4H/goeDD4OXhBuEo4UrhbOGN4a/h0eHz4hXiN+JZ4nrinOK+4uDjAuMk40bjaOOK
46zjzuPw5BLkNORW5HjkmuS85N7lAeUj5UXlZ+WJ5avlzeXw5hLmNOZW5nnmm+a95t/nAuck50bn
aeeL563n0Ofy6BToN+hZ6HvonujA6OPpBeko6UrpbemP6bLp1On36hnqPOpe6oHqpOrG6unrC+su
61Hrc+uW67nr3Ov+7CHsROxm7InsrOzP7PLtFO037Vrtfe2g7cPt5e4I7ivuTu5x7pTut+7a7v3v
IO9D72bvie+s78/v8vAV8DjwW/B+8KHwxfDo8QvxLvFR8XTxmPG78d7yAfIk8kjya/KO8rHy1fL4
8xvzP/Ni84XzqfPM8/D0E/Q29Fr0ffSh9MT06PUL9S/1UvV29Zn1vfXg9gT2J/ZL9m/2kva29tn2
/fch90T3aPeM97D30/f3+Bv4Pvhi+Ib4qvjO+PH5Ffk5+V35gfml+cn57PoQ+jT6WPp8+qD6xPro
+wz7MPtU+3j7nPvA++T8CPws/FD8dfyZ/L384f0F/Sn9Tf1y/Zb9uv3e/gL+J/5L/m/+lP64/tz/
AP8l/0n/bf+S/7b/2///Y2hybQAAAAAAAwAAAACj1wAAVHsAAEzNAACZmgAAJmYAAA9c"""

# レンズ補正モジュールだけを持つ最小の履歴 (darktable lens モジュール v6)。
# darktable の既定プリセットを避けるため、毎回この XMP を明示して読み込ませる。
# XMP_LENSFUN: Lensfun データベースによる補正 (method=1, 全補正)。
XMP_LENSFUN = """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:darktable="http://darktable.sf.net/"
   darktable:xmp_version="4"
   darktable:raw_params="0"
   darktable:auto_presets_applied="1"
   darktable:history_end="1"
   darktable:iop_order_version="0">
   <darktable:history>
    <rdf:Seq>
     <rdf:li
      darktable:num="0"
      darktable:operation="lens"
      darktable:enabled="1"
      darktable:modversion="6"
      darktable:params="0100000007000000000000000000803f0000803f000000000000000000007a440100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000803f0000803f0000803f0000803f00000000"
      darktable:multi_name=""
      darktable:multi_priority="0"
      darktable:blendop_version="10"
      darktable:blendop_params="gz14eJxjYIAACQYYOOHEgAYY0QVwggZ7CB6pfNoAAEkgGQQ="/>
    </rdf:Seq>
   </darktable:history>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""

# XMP_EMBEDDED: RAW 内蔵の補正メタデータ (Sony 等) による補正 (method=0, 全補正)。
# modified フラグは 0 のままにして darktable 側で利用可能な方式を選ばせる
# (内蔵メタデータが無い場合は darktable が Lensfun にフォールバックする)。
XMP_EMBEDDED = XMP_LENSFUN.replace('darktable:params="01',
                                  'darktable:params="00', 1)

# 同じ項目を無効化したもの (補正なし)。
XMP_NONE = """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:darktable="http://darktable.sf.net/"
   darktable:xmp_version="4"
   darktable:raw_params="0"
   darktable:auto_presets_applied="1"
   darktable:history_end="1"
   darktable:iop_order_version="0">
   <darktable:history>
    <rdf:Seq>
     <rdf:li
      darktable:num="0"
      darktable:operation="lens"
      darktable:enabled="0"
      darktable:modversion="6"
      darktable:params="0100000007000000000000000000803f0000803f000000000000000000007a440100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000803f0000803f0000803f0000803f00000000"
      darktable:multi_name=""
      darktable:multi_priority="0"
      darktable:blendop_version="10"
      darktable:blendop_params="gz14eJxjYIAACQYYOOHEgAYY0QVwggZ7CB6pfNoAAEkgGQQ="/>
    </rdf:Seq>
   </darktable:history>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""


# ------------------------------------------------------------------ helpers
def die(msg: str) -> "None":
    print("%s: エラー: %s" % (PROG, msg), file=sys.stderr)
    raise SystemExit(1)


def log(verbose: bool, *args) -> None:
    if verbose:
        print(PROG + ":", *args, file=sys.stderr)


def usage() -> str:
    return """使い方:
  dt-ultrahdr.py [環境変数=値 ...] 入力.ARW 出力.jpg|出力.png

1回の実行につき、配布用 JPEG または HDR10 用 PNG を1枚生成します:
  OUTPUT_MODE=ultrahdr (既定): Display P3 の Ultra HDR JPEG
      (SDR ベース画像 + ゲインマップ、ISO 21496-1 / hdrgm)。
      S26 Ultra、vivo X Fold3、Android 14 Google TV、PC の
      ブラウザ/ビューア、最近のテレビ向け。
  OUTPUT_MODE=srgb: ゲインマップなしの SDR sRGB JPEG。
      同じトーンマップ結果から変換します (Instagram など、
      再エンコードや広色域メタデータ除去を行うサービス向け)。
  OUTPUT_MODE=hdr10: HDR10 動画用の 16bit PQ / BT.2020 RGB PNG。
      ffmpeg などで H.265 (Main 10) の HDR10 MP4 にエンコードする
      連番フレーム向け。EXIF は付与せず、適用オプションを PNG の
      Comment (tEXt) に記録します。PNG は cICP チャンクを含みます。

ホワイトバランスは既定で RAW の撮影時設定 (as-shot) を使用します。
WB_TEMPERATURE に色温度を指定すると上書きできます。ノイズ軽減は
NOISE_REDUCTION で有効にします。
出力は RAW の DefaultCropOrigin/Size に従ってクロップし、EXIF Orientation の
向きで保存します。撮影時の露出補正 (ExposureCompensation) も自動で適用します。
元 RAW の EXIF (撮影情報・GPS・Sony メーカーノート) を出力 JPEG に引き継ぎます
(向き補正済みのため Orientation=1、画像サイズは出力に合わせて更新。
 Sony IDC の ARW 編集履歴は含めません)。
適用した現像オプションは EXIF UserComment に key=value,key=value,... 形式で記録します
(tool=dt-ultrahdr で始まる文字列。lens_applied には実際に使われたレンズ補正
 方式 none / embedded / lensfun を記録。判定できない場合は unknown)。

トーン/出力の環境変数:
  EXPOSURE_EV=auto       露出補正 (段)。auto は RAW の ExposureCompensation
                         (撮影時の露出補正) を exiftool で読み取って適用する。
                         数値を明示すると上書き。例: -1, 0.7, +2
                         exiftool がない場合は auto -> 0 にフォールバック。
  CAMERA_LOOK=off        Sony の撮影時設定を近似反映: off / auto / sony
                         auto は Sony RAW の DRO (DynamicRangeOptimizer) と
                         CreativeStyle を読み、露出・コントラスト・彩度・
                         シャドウ・ハイライトへ近似マッピングします。sony は
                         非 Sony でも警告を出して未適用にします。完全再現では
                         なく、明示した EXPOSURE_EV/CONTRAST/SATURATION/
                         SHADOWS/HIGHLIGHTS は上書きしません (exiftool 必要)。
  LOCAL_TONE_STRENGTH=0  ローカルトーン補正の強さ 0..1
                         (局所的な明暗補正。暗部を持ち上げ明部を抑える。
                          0 = オフ推奨。既存の実装はローカル平均で正規化するため、
                          強すぎると空のグラデーションや全局コントラストが潰れる。
                          必要なら 0.1〜0.2 程度に留める)
  CONTRAST=1.0           18% グレーを軸にした S カーブの強さ 0..2
                         (0 = なし, 1 = Imaging Edge 相当のコントラスト,
                          2 = 強め)。影を沈め、ハイライトを伸ばす。
  SATURATION=1.0         彩度係数 0..2 (リニア RGB の彩度を 18% グレーの
                          明度を保って変更。既定 1.0 = 変更なし)
  SHADOWS=0              シャドウ (-100..100)。負で暗部を暗く、正で明るく
  HIGHLIGHTS=0           ハイライト (-100..100)。正で明部を明るく、負で抑える
  WHITES=0               白レベル (-100..100)。明部の白を持ち上げる /
                          抑える
  BLACKS=0               黒レベル (-100..100)。正で黒基準を持ち上げ、負で
                          潰す
  CLARITY=0              明瞭度 (-100..100)。局所コントラスト (Imaging Edge の
                          明瞭度に相当する中周波の先鋭化)
  DEHAZE=0               かすみ除去 0..100。暗チャンネルプライアで空気光を
                          推定して除去 (0 = オフ)
  WB_TEMPERATURE=auto    ホワイトバランスの色温度 (K)。auto は RAW の撮影時
                          設定 (as-shot) を使用。数値は 1901..25000 K で指定
                          (darktable の temperature モジュールに反映)
  WB_TINT=1.0            ホワイトバランスのティント 0.135..2.326
                          (1.0 = 標準。WB_TEMPERATURE に数値を指定したとき
                          だけ有効)
  NOISE_REDUCTION=0      ノイズ軽減の強さ 0..100 (0 = オフ)。輝度と色差を
                          エッジ保存型フィルタ (guided filter) で平滑化
  NR_EDGE=50             エッジ部のノイズ軽減 0..100
                          (NOISE_REDUCTION が 0 より大きいとき有効)
  NR_COLOR=50            色ノイズ軽減 0..100
                          (NOISE_REDUCTION が 0 より大きいとき有効)
  LENS_PROFILE=auto      auto | none | embedded | <Lensfun レンズ名>
                         auto: RAW 内蔵の補正メタデータ (Sony 等) を使用。
                               無い場合は Lensfun にフォールバック。
                               歪み/色収差/周辺光量を補正 (Imaging Edge 相当)
                         none: 歪み/色収差/周辺光量の補正を無効化
                         embedded: auto と同じく内蔵補正メタデータを使用
                         <レンズ名>: Lensfun の指定プロファイルで補正
                               例 "FE 28-70mm f/3.5-5.6 OSS" (exiftool が必要)
  LENS_CAMERA=           LENS_PROFILE をレンズ名で指定した際のカメラ
                         Model 上書き (例: ILCE-7M3)。exiftool を使用。
  HDR_MAX_NITS=auto      Ultra HDR の HDR 上限 (nit)。auto はゲインマップ
                         解像度のブロック平均ピーク (最大 RGB) を 1000 nit
                         単位で切り上げて、さらに +1000 した値
                         (下限 1000、上限 10000)。数値で固定 (203..10000)。
                         HDR10 では auto は PQ 上限の 10000 nit まで保持し、
                         実際のピーク nit を結果に表示します。数値で固定した
                         場合はその値をクリップ上限にします。
  MAX_DIM=0              出力長辺の最大ピクセル数。0 = 元サイズ
  JPEG_QUALITY=95        ベース SDR JPEG の品質 1..100
  GAINMAP_QUALITY=95     ゲインマップ JPEG の品質 1..100
  GAINMAP_SCALE=4        ゲインマップの縮小率 1..128

実行時の環境変数:
  THREADS=<nproc>        darktable とトーンマップ/PNG圧縮のワーカースレッド数
                         (既定: nproc)
  ULTRAHDR_APP=<パス>    ultrahdr_app バイナリ (既定: PATH、
                         /usr/local/bin、/usr/bin を検索)
  TMPDIR=/tmp            一時ファイル置き場 (PFM が大きい: 6048x4024 で
                         約 290 MB。/tmp が小さな tmpfs なら別ディスクへ)
  VERBOSE=0              1 = darktable / 処理ログを表示
  KEEP_TEMP=0            1 = 一時ディレクトリを終了時に残してパスを表示

例:
  ./dt-ultrahdr.py photo.arw photo.uhdr.jpg
  EXPOSURE_EV=-0.7 LOCAL_TONE_STRENGTH=0.2 ./dt-ultrahdr.py photo.arw out.jpg
  OUTPUT_MODE=srgb ./dt-ultrahdr.py photo.arw photo_instagram.jpg
  CAMERA_LOOK=auto OUTPUT_MODE=srgb ./dt-ultrahdr.py photo.arw camera_look.jpg
  OUTPUT_MODE=hdr10 ./dt-ultrahdr.py photo.arw frame_0001.png
  LENS_PROFILE=none ./dt-ultrahdr.py photo.arw out.jpg
  LENS_PROFILE=embedded ./dt-ultrahdr.py sigma14.arw out.jpg
  LENS_PROFILE="E 28-200mm F2.8-5.6 A071" ./dt-ultrahdr.py photo.arw out.jpg
"""


def parse_cli(argv):
    """先頭の NAME=VALUE を環境変数として取り込み、残りを入力/出力にする。"""
    if argv and argv[0] == "--":
        argv = argv[1:]
    i = 0
    assign = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
    while i < len(argv):
        if assign.match(argv[i]) and not os.path.exists(argv[i]):
            name, value = argv[i].split("=", 1)
            os.environ[name] = value
            i += 1
        else:
            break
    return argv[i:]


def resolve_auto_nits(peak_nits):
    """写真の実効ピーク輝度から Ultra HDR のターゲット表示ピークを決める。

    1000 nit 単位で切り上げた値に、さらに 1000 nit を加える
    (0 -> 1000, 1..1000 -> 2000, 1000.1..2000 -> 3000, ...)。
    上限は 10000 nit。
    """
    if not math.isfinite(peak_nits) or peak_nits <= 0.0:
        return 1000.0
    value = math.ceil(peak_nits / 1000.0) * 1000.0 + 1000.0
    return min(10000.0, max(1000.0, value))


def env_float(name, default, lo, hi):
    raw = os.environ.get(name, str(default))
    try:
        value = float(raw)
    except ValueError:
        die("%s は数値で指定してください (指定値: %s)" % (name, raw))
    if not (lo <= value <= hi):
        die("%s は [%s, %s] の範囲で指定してください (指定値: %s)"
            % (name, lo, hi, raw))
    return value


def env_int(name, default, lo, hi):
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw, 10)
    except ValueError:
        die("%s は整数で指定してください (指定値: %s)" % (name, raw))
    if not (lo <= value <= hi):
        die("%s は [%s, %s] の整数で指定してください (指定値: %s)"
            % (name, lo, hi, raw))
    return value


def env_flag(name, default=0):
    raw = os.environ.get(name, str(default))
    if raw not in ("0", "1"):
        die("%s は 0 または 1 を指定してください (指定値: %s)" % (name, raw))
    return raw == "1"


def which(cmd):
    return shutil.which(cmd)


# ----------------------------------------------------------- WB (Kelvin)
# darktable の temperature モジュール (modversion 4) と同じ式で、
# 色温度・ティントからカメラ RGB の乗数を求める。cameras.xml の
# ColorMatrix を XYZ_to_CAM として使い、色温度から XYZ を作る。
# 4000K 未満は黒体放射、4000K 以上は CIE 昼光成分 (darktable と同じ)。
# CIE 昼光成分を CIE 1931 観測者で積分した定数 (380..780nm, 5nm 刻み)。
_CIE_DAYLIGHT_I = (
    (2049.11675760, 2135.33370325, 2474.02821150),
    (37.49017115, 38.51781635, 696.28509550),
    (42.62106785, 15.25851660, -47.18035250),
)


def _planckian_xy(temp_k):
    # Kim et al. (2002) の Planck 軌跡近似 (1667..25000K)。
    t = float(temp_k)
    if t < 4000.0:
        x = (-0.2661239e9 / t ** 3 - 0.2343589e6 / t ** 2
             + 0.8776956e3 / t + 0.179910)
    else:
        x = (-3.0258469e9 / t ** 3 + 2.1070379e6 / t ** 2
             + 0.2226347e3 / t + 0.240390)
    if t < 2222.0:
        y = -1.1063814 * x ** 3 - 1.34811020 * x ** 2 + 2.18555832 * x - 0.20219683
    elif t < 4000.0:
        y = -0.9549476 * x ** 3 - 1.37418593 * x ** 2 + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * x ** 3 - 5.87338670 * x ** 2 + 3.75112997 * x - 0.37001483
    return x, y


def _daylight_xy(temp_k):
    t = float(temp_k)
    if t <= 7000.0:
        x = -4.6070e9 / t ** 3 + 2.9678e6 / t ** 2 + 0.09911e3 / t + 0.244063
    else:
        x = -2.0064e9 / t ** 3 + 1.9018e6 / t ** 2 + 0.24748e3 / t + 0.237040
    y = -3.000 * x * x + 2.870 * x - 0.275
    return x, y


def _temperature_to_xyz(temp_k):
    if temp_k < 4000.0:
        x, y = _planckian_xy(temp_k)
        xyz = np.array([x / y, 1.0, (1.0 - x - y) / y], dtype=np.float64)
    else:
        x, y = _daylight_xy(temp_k)
        m = 0.0241 + 0.2562 * x - 0.7341 * y
        m1 = (-1.3515 - 1.7703 * x + 5.9114 * y) / m
        m2 = (0.0300 - 31.4424 * x + 30.0717 * y) / m
        i0, i1, i2 = (np.array(v, dtype=np.float64) for v in _CIE_DAYLIGHT_I)
        xyz = i0 + m1 * i1 + m2 * i2
        xyz /= float(xyz.max())
    return xyz


def _cameras_xml_path():
    candidates = []
    dt = shutil.which("darktable-cli")
    if dt:
        prefix = os.path.dirname(os.path.dirname(os.path.realpath(dt)))
        candidates += [
            os.path.join(prefix, "share", "darktable", "rawspeed", "cameras.xml"),
            os.path.join(prefix, "share", "darktable", "cameras.xml"),
        ]
    candidates += [
        "/usr/share/darktable/rawspeed/cameras.xml",
        "/usr/local/share/darktable/rawspeed/cameras.xml",
        "/usr/share/darktable/cameras.xml",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _camera_matrix_from_xml(path, make, model):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    make_c = (make or "").strip().casefold()
    model_c = (model or "").strip().casefold()
    if not model_c:
        return None
    cam = None
    for node in root.iter("Camera"):
        cmake = (node.attrib.get("make") or "").strip().casefold()
        cmodel = (node.attrib.get("model") or "").strip().casefold()
        if cmodel == model_c and (not make_c or cmake == make_c):
            cam = node
            break
        for ident in node.findall("ID"):
            imake = (ident.attrib.get("make") or "").strip().casefold()
            imodel = (ident.attrib.get("model") or "").strip().casefold()
            if imodel == model_c and (not make_c or imake == make_c or imake == cmake):
                cam = node
                break
        if cam is not None:
            break
    if cam is None:
        for node in root.iter("Camera"):
            cmodel = (node.attrib.get("model") or "").strip().casefold()
            if cmodel == model_c:
                cam = node
                break
    if cam is None:
        return None
    for cm in cam.findall(".//ColorMatrix"):
        rows = []
        for row in cm.findall("ColorMatrixRow"):
            vals = [int(v) for v in (row.text or "").split()]
            if len(vals) >= 3:
                rows.append(vals[:3])
        if len(rows) >= 3:
            return np.array(rows[:3], dtype=np.float64) / 10000.0
    return None


def darktable_temperature_hex(input_path, temp_k, tint=1.0, verbose=False):
    """色温度・ティントから darktable temperature の XMP params を作る。"""
    exiftool = shutil.which("exiftool")
    if not exiftool:
        die("WB_TEMPERATURE を指定するには exiftool が必要です")
    res = subprocess.run(
        [exiftool, "-j", "-Make", "-Model", input_path],
        capture_output=True, text=True, check=False)
    if res.returncode != 0 or not res.stdout.strip():
        die("WB_TEMPERATURE 用に RAW の Make/Model を読み取れませんでした")
    try:
        info = json.loads(res.stdout)[0]
    except (ValueError, IndexError):
        die("WB_TEMPERATURE 用に RAW の Make/Model を読み取れませんでした")
    make = str(info.get("Make", ""))
    model = str(info.get("Model", ""))
    xml_path = _cameras_xml_path()
    if not xml_path:
        die("darktable の cameras.xml が見つかりません")
    matrix = _camera_matrix_from_xml(xml_path, make, model)
    if matrix is None:
        die("カメラ (%s %s) のカラーマトリクスが %s に見つかりません"
            % (make, model, xml_path))
    xyz = _temperature_to_xyz(float(temp_k))
    xyz[1] /= float(tint)
    cam = matrix @ xyz
    if np.any(cam <= 0.0):
        die("WB_TEMPERATURE/WB_TINT から有効なホワイトバランス係数を計算できません")
    mul = 1.0 / cam
    red = float(mul[0] / mul[1])
    green = 1.0
    blue = float(mul[2] / mul[1])
    if not (0.0 < red <= 8.0 and 0.0 < blue <= 8.0):
        die("WB_TEMPERATURE/WB_TINT の係数が範囲外です "
            "(R=%.3f, B=%.3f)" % (red, blue))
    log(verbose, "ホワイトバランス: %.0fK, tint=%.3f -> R=%.4f G=%.4f B=%.4f"
        % (temp_k, tint, red, green, blue))
    return struct.pack("<4fi", red, green, blue, float("nan"), 2).hex()


def build_xmp(base, temperature_hex=None):
    """darktable の最小 XMP に temperature モジュールを追加する。"""
    if not temperature_hex:
        return base
    li = (
        '     <rdf:li\n'
        '      darktable:num="1"\n'
        '      darktable:operation="temperature"\n'
        '      darktable:enabled="1"\n'
        '      darktable:modversion="4"\n'
        '      darktable:params="%s"\n'
        '      darktable:multi_name=""\n'
        '      darktable:multi_priority="0"\n'
        '      darktable:blendop_version="10"\n'
        '      darktable:blendop_params="gz14eJxjYIAACQYYOOHEgAYY0QVwggZ7CB6pfNoAAEkgGQQ="/>\n'
        % temperature_hex
    )
    out = base.replace('darktable:history_end="1"',
                       'darktable:history_end="2"', 1)
    return out.replace("    </rdf:Seq>", li + "    </rdf:Seq>", 1)


# ------------------------------------------------------------------- PFM IO
class PfmReader:
    """darktable の PFM (float32 RGB、下から上の行順) を分割して読む。"""

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        magic = self.f.readline().strip()
        if magic != b"PF":
            self.close()
            raise ValueError("非対応の PFM ヘッダです (PF を想定): %r" % magic)
        dims = self.f.readline().split()
        if len(dims) != 2:
            self.close()
            raise ValueError("PFM のサイズ行が不正です")
        try:
            self.w, self.h = int(dims[0]), int(dims[1])
            scale = float(self.f.readline().strip())
        except Exception:
            self.close()
            raise
        if self.w <= 0 or self.h <= 0:
            self.close()
            raise ValueError("PFM のサイズが不正です: %dx%d" % (self.w, self.h))
        self.offset = self.f.tell()
        # PFM のスケール値: 負ならリトルエンディアン、正ならビッグエンディアン。
        self.dtype = "<f4" if scale < 0 else ">f4"
        self.bottom_up = True
        self._lock = threading.Lock()

    def read_rows(self, y0, y1):
        """上から数えた [y0, y1) 行を float32 RGB で返す。"""
        nrows = y1 - y0
        file_row0 = self.h - y1 if self.bottom_up else y0
        count = nrows * self.w * 3
        with self._lock:
            self.f.seek(self.offset + file_row0 * self.w * 3 * 4)
            arr = np.fromfile(self.f, dtype=self.dtype, count=count)
        if arr.size != count:
            raise ValueError(
                "PFM が途中で切れています: %d 個の float を想定、実際は %d 個"
                % (count, arr.size))
        arr = arr.reshape(nrows, self.w, 3)
        if self.bottom_up:
            arr = arr[::-1]
        return np.ascontiguousarray(arr, dtype=np.float32)

    def close(self):
        self.f.close()


def resize_f32(arr, size, resample):
    im = Image.fromarray(np.ascontiguousarray(arr, dtype=np.float32), mode="F")
    return np.array(im.resize(size, resample), dtype=np.float32)


def blur_lowres(arr, sigma):
    r = max(1, int(math.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float32)
    k = np.exp(-(x * x) / np.float32(2.0 * sigma * sigma)).astype(np.float32)
    k /= k.sum()
    h, w = arr.shape
    pad = np.pad(arr, ((0, 0), (r, r)), mode="edge")
    tmp = np.zeros_like(arr)
    for i, weight in enumerate(k):
        tmp += weight * pad[:, i:i + w]
    pad = np.pad(tmp, ((r, r), (0, 0)), mode="edge")
    out = np.zeros_like(arr)
    for i, weight in enumerate(k):
        out += weight * pad[i:i + h, :]
    return out


def _box_mean(a, r):
    """端を複製して半径 r のボックス平均を取る (cumsum で省メモリ・高速)。"""
    if r <= 0:
        return a.astype(np.float32, copy=True)
    h, w = a.shape
    ap = np.pad(a, ((r, r), (r, r)), mode="edge")
    cs = np.cumsum(ap, axis=1, dtype=np.float64)
    cs = np.concatenate(
        [np.zeros((cs.shape[0], 1), dtype=np.float64), cs], axis=1)
    hs = cs[:, 2 * r + 1:2 * r + 1 + w] - cs[:, :w]
    cs2 = np.cumsum(hs, axis=0, dtype=np.float64)
    cs2 = np.concatenate(
        [np.zeros((1, w), dtype=np.float64), cs2], axis=0)
    vs = cs2[2 * r + 1:2 * r + 1 + h, :] - cs2[:h, :]
    out = (vs / float((2 * r + 1) ** 2)).astype(np.float32)
    del ap, cs, hs, cs2, vs
    return out


def _guided_self(guidance, r, eps):
    mean_i = _box_mean(guidance, r)
    corr = _box_mean(guidance * guidance, r)
    var = corr - mean_i * mean_i
    np.maximum(var, np.float32(0.0), out=var)
    a = var / (var + np.float32(eps))
    b = mean_i * (np.float32(1.0) - a)
    out = _box_mean(a, r) * guidance + _box_mean(b, r)
    del mean_i, corr, var, a, b
    return out


def _guided_chroma(guidance, p, mean_i, var_i, r, eps):
    mean_p = _box_mean(p, r)
    mean_ip = _box_mean(guidance * p, r)
    cov = mean_ip - mean_i * mean_p
    a = cov / (var_i + np.float32(eps))
    b = mean_p - a * mean_i
    out = _box_mean(a, r) * guidance + _box_mean(b, r)
    del mean_p, mean_ip, cov, a, b
    return out


def denoise_rgb(X, strength, edge=50.0, color=50.0, r_luma=2, r_chroma=3):
    """シーンリニア RGB のノイズ軽減 (log 輝度と log 色比の guided filter)。

    strength (0..100) は輝度ノイズ軽減の強さ。color (0..100) は色ノイズ
    軽減の強さで、strength と color の積で色差を平滑化する。edge (0..100)
    はエッジ部の平滑化の強さ (大きいほどエッジも滑らかにする)。
    """
    if strength <= 0.0:
        return X
    luma_r = np.float32(0.22897456)   # Display P3 D65 の輝度係数
    luma_g = np.float32(0.69173852)
    luma_b = np.float32(0.07928691)
    eps = np.float32(1e-4)
    s_luma = np.float32(strength / 100.0)
    s_chroma = np.float32(strength / 100.0 * color / 100.0)
    edge_factor = np.float32(0.25 + 1.75 * edge / 100.0)

    y = luma_r * X[..., 0] + luma_g * X[..., 1] + luma_b * X[..., 2]
    np.maximum(y, eps, out=y)
    np.log2(y, out=y)
    log_y = y
    del y
    q_luma = _guided_self(log_y, r_luma,
                          np.float32(0.05) * edge_factor)
    log_y2 = log_y + s_luma * (q_luma - log_y)
    del q_luma

    log_r = np.log2(np.maximum(X[..., 0], eps))
    log_b = np.log2(np.maximum(X[..., 2], eps))
    cr = log_r - log_y
    cb = log_b - log_y
    del log_r, log_b
    if color > 0.0:
        mean_i = _box_mean(log_y, r_chroma)
        var_i = _box_mean(log_y * log_y, r_chroma) - mean_i * mean_i
        np.maximum(var_i, np.float32(0.0), out=var_i)
        eps_c = np.float32(0.02) * edge_factor
        q_cr = _guided_chroma(log_y, cr, mean_i, var_i, r_chroma, eps_c)
        q_cb = _guided_chroma(log_y, cb, mean_i, var_i, r_chroma, eps_c)
        cr = cr + s_chroma * (q_cr - cr)
        cb = cb + s_chroma * (q_cb - cb)
        del mean_i, var_i, q_cr, q_cb
    del log_y

    y2 = np.exp2(log_y2)
    r2 = y2 * np.exp2(cr)
    b2 = y2 * np.exp2(cb)
    g2 = (y2 - luma_r * r2 - luma_b * b2) / luma_g
    out = np.empty_like(X)
    out[..., 0] = r2
    out[..., 1] = g2
    out[..., 2] = b2
    np.maximum(out, np.float32(0.0), out=out)
    del y2, r2, g2, b2, log_y2, cr, cb
    return out


def pq_oetf(v):
    v = np.clip(v, np.float32(0.0), np.float32(1.0))
    m1 = np.float32(2610.0 / 16384.0)
    m2 = np.float32(2523.0 / 4096.0 * 128.0)
    c1 = np.float32(3424.0 / 4096.0)
    c2 = np.float32(2413.0 / 4096.0 * 32.0)
    c3 = np.float32(2392.0 / 4096.0 * 32.0)
    p = np.power(v, m1)
    return np.power((c1 + c2 * p) / (np.float32(1.0) + c3 * p), m2)


def pq_eotf(v):
    """PQ 符号値 (0..1) を 10000 nit = 1.0 の相対輝度に戻す。"""
    v = np.clip(v, np.float32(0.0), np.float32(1.0))
    m1 = np.float32(2610.0 / 16384.0)
    m2 = np.float32(2523.0 / 4096.0 * 128.0)
    c1 = np.float32(3424.0 / 4096.0)
    c2 = np.float32(2413.0 / 4096.0 * 32.0)
    c3 = np.float32(2392.0 / 4096.0 * 32.0)
    p = np.power(v, np.float32(1.0) / m2)
    return np.power(np.maximum(p - c1, np.float32(0.0))
                    / (c2 - c3 * p), np.float32(1.0 / m1))


def encode_ultrahdr(ultrahdr_app, hdr_raw, base_jpg, width, height,
                    gainmap_scale, gainmap_quality, target_nits, out_path,
                    tmp, verbose=False):
    """ultrahdr_app で Ultra HDR JPEG を生成する。"""
    cmd = [
        ultrahdr_app, "-m", "0",
        "-p", hdr_raw,
        "-i", base_jpg,
        "-w", str(width), "-h", str(height),
        "-C", "1", "-c", "1", "-t", "2", "-a", "5",
        "-s", str(gainmap_scale),
        "-Q", str(gainmap_quality),
        "-D", "1", "-k", "1",
        "-L", "%g" % target_nits,
        "-z", out_path,
    ]
    if verbose:
        res = subprocess.run(cmd)
    else:
        log_path = os.path.join(tmp, "ultrahdr.log")
        with open(log_path, "wb") as log_f:
            res = subprocess.run(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        if res.returncode != 0:
            with open(log_path, "rb") as log_f:
                sys.stderr.write(log_f.read().decode("utf-8", "replace"))
    if res.returncode != 0:
        die("ultrahdr_app が失敗しました")
    if not os.path.exists(out_path) or not os.path.getsize(out_path):
        die("ultrahdr_app が出力ファイルを作成しませんでした")


def srgb_oetf(v):
    v = np.clip(v, np.float32(0.0), np.float32(1.0))
    return np.where(
        v <= np.float32(0.0031308),
        np.float32(12.92) * v,
        np.float32(1.055) * np.power(v, np.float32(1.0 / 2.4)) - np.float32(0.055),
    )


class Png16Writer:
    """16bit RGB PNG を上から行順にチャンク単位で書き出す。

    Pillow は 16bit RGB PNG の書き出しに対応していないため、zlib と
    PNG チャンクを直接扱う。色情報として cICP (BT.2020 / PQ / RGB / full)
    を付与し、必要なら Comment (tEXt) も書き込む。
    """

    _SIGNATURE = b"\x89PNG\r\n\x1a\n"
    _IDAT_LIMIT = 1 << 20
    _ZLIB_HEADER = b"\x78\x9c"  # zlib, window 15, deflate level 6

    def __init__(self, path, width, height):
        self.width = width
        self.height = height
        self.rows_written = 0
        self.finished = False
        self.f = open(path, "wb")
        self._idat = bytearray()
        self._zlib = zlib.compressobj(6)
        self._parallel = False
        self._adler = 1
        self.f.write(self._SIGNATURE)
        # IHDR: 16bit, color type 2 (truecolor RGB), compression/filter/interlace 0
        self._write_chunk(
            b"IHDR", struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0))
        # cICP: BT.2020 primaries (9), PQ transfer (16), RGB matrix (0),
        # full range (1)
        self._write_chunk(b"cICP", bytes((9, 16, 0, 1)))

    def _write_chunk(self, tag, data):
        self.f.write(struct.pack(">I", len(data)))
        self.f.write(tag)
        self.f.write(data)
        self.f.write(struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

    def _emit(self, data, final=False):
        self._idat.extend(data)
        while len(self._idat) >= self._IDAT_LIMIT:
            self._write_chunk(b"IDAT", bytes(self._idat[:self._IDAT_LIMIT]))
            del self._idat[:self._IDAT_LIMIT]
        if final and self._idat:
            self._write_chunk(b"IDAT", bytes(self._idat))
            self._idat.clear()

    @staticmethod
    def _filtered_rows(rgb16, width):
        rgb16 = np.asarray(rgb16)
        nrows = rgb16.shape[0]
        if rgb16.shape != (nrows, width, 3):
            raise ValueError("PNG の行サイズが不正です: %r" % (rgb16.shape,))
        big = np.ascontiguousarray(rgb16, dtype=">u2")
        packed = big.view(np.uint8).reshape(nrows, width * 6)
        raw = np.empty((nrows, 1 + width * 6), dtype=np.uint8)
        raw[:, 0] = 0  # filter type: None
        raw[:, 1:] = packed
        return raw

    @staticmethod
    def encode_segment(rgb16, width, final):
        """1 チャンク分の行を raw deflate セグメントに圧縮する。

        各セグメントは SYNC_FLUSH でバイト境界に揃え、最後だけ FINISH に
        する。連結したものを 1 本の zlib ストリームとして読める。
        戻り値は (圧縮バイト列, 展開後の長さ, adler32)。
        """
        raw = Png16Writer._filtered_rows(rgb16, width)
        comp = zlib.compressobj(6, zlib.DEFLATED, -15)
        out = comp.compress(raw.tobytes())
        out += comp.flush(zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH)
        return out, raw.size, zlib.adler32(raw)

    @staticmethod
    def _adler_combine(adler1, adler2, length2):
        mod = 65521
        s1 = ((adler1 & 0xffff) + (adler2 & 0xffff) - 1) % mod
        s2 = ((adler1 >> 16) + (adler2 >> 16)
              + length2 * ((adler1 & 0xffff) - 1)) % mod
        return s1 | (s2 << 16)

    def write_segment(self, segment, raw_len, adler, rows):
        """並列圧縮済みの deflate セグメントを IDAT 列に追記する。"""
        if raw_len != rows * (1 + self.width * 6):
            raise ValueError("PNG セグメントの行サイズが不正です: %d" % raw_len)
        if not self._parallel:
            self._parallel = True
            self._emit(self._ZLIB_HEADER)
        self._emit(segment)
        self._adler = self._adler_combine(self._adler, adler, raw_len)
        self.rows_written += rows

    def write_rows(self, rgb16):
        raw = self._filtered_rows(rgb16, self.width)
        nrows = raw.shape[0]
        self._emit(self._zlib.compress(raw.tobytes()))
        self.rows_written += nrows
        del raw

    def finish(self, comment=None):
        if self.rows_written != self.height:
            raise ValueError("PNG の行数が足りません: %d / %d"
                             % (self.rows_written, self.height))
        if self._parallel:
            self._emit(struct.pack(">I", self._adler & 0xffffffff), final=True)
        else:
            self._emit(self._zlib.flush(), final=True)
        if comment:
            self._write_chunk(
                b"tEXt", b"Comment\x00" + comment.encode("latin-1", "replace"))
        self._write_chunk(b"IEND", b"")
        self.f.close()
        self.finished = True

    def close(self):
        if not self.finished:
            try:
                self.f.close()
            finally:
                self.finished = True


def _parse_pair(value):
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return int(round(float(value[0]))), int(round(float(value[1])))
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        parts = value.replace(",", " ").split()
        if len(parts) == 2:
            try:
                return int(round(float(parts[0]))), int(round(float(parts[1])))
            except ValueError:
                return None
    return None


def get_crop_rect(input_path, W, H, verbose=False):
    """RAW の DefaultCropOrigin/Size と Orientation から出力クロップを求める。

    戻り値は darktable 出力 (W x H、向き補正済み) 上の (x, y, w, h)。
    exiftool が無い、またはタグが無い場合は全画面 (0, 0, W, H)。
    """
    full = (0, 0, W, H)
    exiftool = shutil.which("exiftool")
    if not exiftool or not input_path:
        return full
    try:
        res = subprocess.run(
            [exiftool, "-j", "-n", "-DefaultCropOrigin", "-DefaultCropSize",
             "-Orientation", "-ImageWidth", "-ImageHeight", input_path],
            capture_output=True, text=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            return full
        data = json.loads(res.stdout)[0]
    except (OSError, ValueError, IndexError):
        return full
    origin = _parse_pair(data.get("DefaultCropOrigin"))
    size = _parse_pair(data.get("DefaultCropSize"))
    try:
        orientation = int(data.get("Orientation", 1))
        raw_w = int(data.get("ImageWidth", 0))
        raw_h = int(data.get("ImageHeight", 0))
    except (TypeError, ValueError):
        return full
    if not origin or not size or raw_w <= 0 or raw_h <= 0:
        return full
    if not (1 <= orientation <= 8):
        orientation = 1
    ox, oy = origin
    cw, ch = size
    if ox < 0 or oy < 0 or cw <= 0 or ch <= 0:
        return full
    if ox + cw > raw_w or oy + ch > raw_h:
        return full

    # 生 RAW 座標のクロップ矩形を、EXIF Orientation を適用した向きに変換。
    if orientation in (1, 2, 3, 4):
        full_w, full_h = raw_w, raw_h
    else:
        full_w, full_h = raw_h, raw_w
    if orientation == 1:
        ux, uy, uw, uh = ox, oy, cw, ch
    elif orientation == 2:
        ux, uy, uw, uh = raw_w - ox - cw, oy, cw, ch
    elif orientation == 3:
        ux, uy, uw, uh = raw_w - ox - cw, raw_h - oy - ch, cw, ch
    elif orientation == 4:
        ux, uy, uw, uh = ox, raw_h - oy - ch, cw, ch
    elif orientation == 5:
        ux, uy, uw, uh = oy, ox, ch, cw
    elif orientation == 6:
        ux, uy, uw, uh = raw_h - oy - ch, ox, ch, cw
    elif orientation == 7:
        ux, uy, uw, uh = raw_h - oy - ch, raw_w - ox - cw, ch, cw
    else:  # orientation == 8
        ux, uy, uw, uh = oy, raw_w - ox - cw, ch, cw

    # darktable の出力サイズは向き補正後の全画面を MAX_DIM に縮小したもの。
    sx = float(W) / float(full_w)
    sy = float(H) / float(full_h)
    x = int(round(ux * sx))
    y = int(round(uy * sy))
    w = int(round(uw * sx))
    h = int(round(uh * sy))
    x = max(0, min(x, W - 1))
    y = max(0, min(y, H - 1))
    w = max(1, min(w, W - x))
    h = max(1, min(h, H - y))
    if verbose:
        log(True, "EXIF クロップ: 生 %dx%d -> %dx%d, Origin=(%d,%d), "
            "Size=%dx%d, Orientation=%d -> 出力 (%d,%d) %dx%d"
            % (raw_w, raw_h, full_w, full_h, ox, oy, cw, ch, orientation,
               x, y, w, h))
    return x, y, w, h


def _lensfun_split_words(text):
    """Lensfun の lfFuzzyStrCmp::Split 相当の単語分割。"""
    words = []
    if not text:
        return words
    s = str(text)
    n = len(s)
    i = 0

    def is_punct(ch):
        return ord(ch) < 128 and not ch.isalnum() and not ch.isspace()

    while i < n:
        while i < n and s[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        c = s[i]
        i += 1
        strip_suffix = 0
        if c.isdigit():
            while i < n and (s[i].isdigit() or s[i] == "."):
                i += 1
            if i - start >= 2 and s[i - 2:i] == ".0":
                strip_suffix = 2
        elif is_punct(c):
            while i < n and is_punct(s[i]):
                i += 1
        else:
            while (i < n and not s[i].isspace() and not s[i].isdigit()
                   and not is_punct(s[i])):
                i += 1
        word = s[start:i]
        if strip_suffix:
            word = word[:-strip_suffix]
        if (len(word) == 1 and (is_punct(word) or word.lower() == "f")
                and word not in ("*", "+")):
            continue
        words.append(word.casefold())
    words.sort()
    return words


def _lensfun_fuzzy_match(pattern, candidate):
    """Lensfun の strict な単語一致 (lfFuzzyStrCmp) を近似する。"""
    pw = _lensfun_split_words(pattern)
    if not pw:
        return False
    mw = _lensfun_split_words(candidate)
    if not mw:
        return False
    j = 0
    for p in pw:
        while j < len(mw) and mw[j] < p:
            j += 1
        if j >= len(mw) or mw[j] != p:
            return False
        j += 1
    return True


def _lensfun_data_dirs():
    dirs = []
    for path in (
        "/usr/share/lensfun/version_1",
        "/usr/local/share/lensfun/version_1",
        os.path.expanduser("~/.local/share/lensfun/version_1"),
        os.path.expanduser("~/.local/share/lensfun/updates/version_1"),
        "/var/lib/lensfun-updates/version_1",
    ):
        if os.path.isdir(path) and path not in dirs:
            dirs.append(path)
    return dirs


def _lensfun_has_profile(maker, model, lens_model):
    """darktable の Lensfun フォールバックで補正が適用されるか近似判定する。"""
    dirs = _lensfun_data_dirs()
    if not dirs:
        return False
    cameras = []
    lenses = []
    mounts = {}
    for d in dirs:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".xml"):
                continue
            try:
                root = ET.parse(os.path.join(d, name)).getroot()
            except (OSError, ET.ParseError):
                continue
            for m in root.findall("mount"):
                mname = (m.findtext("name") or "").strip()
                if not mname:
                    continue
                compats = [(c.text or "").strip()
                           for c in m.findall("compat") if c.text]
                mounts.setdefault(mname, []).extend(compats)
            for cam in root.findall("camera"):
                makers = [(x.text or "").strip()
                          for x in cam.findall("maker") if x.text]
                models = [(x.text or "").strip()
                          for x in cam.findall("model") if x.text]
                mount = (cam.findtext("mount") or "").strip()
                cameras.append((makers, models, mount))
            for lens in root.findall("lens"):
                models = [(x.text or "").strip()
                          for x in lens.findall("model") if x.text]
                lmounts = [(x.text or "").strip()
                           for x in lens.findall("mount") if x.text]
                lenses.append((models, lmounts))

    maker = (maker or "").strip()
    model = (model or "").strip()
    lens_model = (lens_model or "").strip()
    # darktable の _lens_sanitize と同じく " or " と " (" 以降を落とす。
    cut = None
    for sep in (" or ", " ("):
        pos = lens_model.find(sep)
        if pos > 0 and (cut is None or pos < cut):
            cut = pos
    if cut is not None:
        lens_model = lens_model[:cut]

    camera = None
    if maker or model:
        for cam_makers, cam_models, cam_mount in cameras:
            if maker and not any(_lensfun_fuzzy_match(maker, x)
                                 for x in cam_makers):
                continue
            if model and not any(_lensfun_fuzzy_match(model, x)
                                 for x in cam_models):
                continue
            camera = (cam_mount,)
            break

    def mount_compatible(cam_mount, lmounts):
        if not lmounts:
            return True
        if not cam_mount:
            return True
        allowed = {cam_mount}
        allowed.update(mounts.get(cam_mount, []))
        return any(m in allowed for m in lmounts)

    def find_lens(pattern):
        for lens_models, lmounts in lenses:
            if not any(_lensfun_fuzzy_match(pattern, x)
                       for x in lens_models):
                continue
            if camera is not None and not mount_compatible(camera[0], lmounts):
                continue
            return True
        return False

    if lens_model:
        if find_lens(lens_model):
            return True
        # 固定レンズカメラは Lensfun 検索でレンズ名が空の場合がある。
        if camera is not None and camera[0][:1].islower():
            return any(mount_compatible(camera[0], lmounts)
                       for _, lmounts in lenses)
        return False
    if camera is not None and camera[0][:1].islower():
        return any(mount_compatible(camera[0], lmounts)
                   for _, lmounts in lenses)
    return False


def _exiftool_lens_info(input_path, exiftool):
    tags = [
        "Make", "Model", "LensModel", "FocalLength",
        "DistortionCorrParams", "ChromaticAberrationCorrParams",
        "VignettingCorrParams",
        "GeometricDistortionParams", "ChromaticAberrationParams",
        "VignettingParams",
    ]
    cmd = [exiftool, "-j", "-G1", "-s", "-n"]
    cmd += ["-" + t for t in tags] + [input_path]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
        obj = data[0]
    except (ValueError, IndexError, TypeError):
        return None
    info = {}
    for key, value in obj.items():
        tag = key.split(":", 1)[-1]
        info.setdefault(tag, []).append(value)
    return info


def _exiftool_scalar(info, tag):
    for value in info.get(tag, []):
        if isinstance(value, (str, int, float)):
            return str(value)
        if isinstance(value, list) and value:
            return str(value[0])
    return ""


def _exiftool_ints(value):
    if isinstance(value, list):
        try:
            return [int(x) for x in value]
        except (TypeError, ValueError):
            return []
    if isinstance(value, (int, float)):
        return [int(value)]
    if isinstance(value, str):
        try:
            return [int(float(x)) for x in value.replace(",", " ").split()]
        except ValueError:
            return []
    return []


def _has_embedded_lens_correction(input_path, exiftool, info):
    """darktable が内蔵補正メタデータを利用可能と判定するか確認する。"""
    # DNG OpcodeList3 の WarpRectilinear (1) / FixVignetteRadial (3)
    try:
        res = subprocess.run(
            [exiftool, "-b", "-OpcodeList3", input_path],
            capture_output=True)
        raw = res.stdout
        raw_ok = res.returncode == 0
    except OSError:
        raw = b""
        raw_ok = False
    if raw_ok and raw:
        if b"WarpRectilinear" in raw or b"FixVignetteRadial" in raw:
            return "dng"
        if len(raw) >= 4:
            count = struct.unpack_from(">I", raw, 0)[0]
            off = 4
            for _ in range(min(count, 4096)):
                if off + 16 > len(raw):
                    break
                opcode, _unused, _flags, psize = struct.unpack_from(
                    ">IIII", raw, off)
                if opcode in (1, 3):
                    return "dng"
                off += 16 + psize

    # Sony の内蔵補正パラメータ
    dvals = [_exiftool_ints(v) for v in info.get("DistortionCorrParams", [])]
    cvals = [_exiftool_ints(v)
             for v in info.get("ChromaticAberrationCorrParams", [])]
    vvals = [_exiftool_ints(v) for v in info.get("VignettingCorrParams", [])]
    for d in dvals:
        for c in cvals:
            for v in vvals:
                if d and c and v:
                    nc = d[0]
                    if 0 <= nc <= 16 and 2 * nc == c[0] and nc == v[0]:
                        return "sony"

    # Fujifilm の内蔵補正パラメータ
    dvals = [_exiftool_ints(v)
             for v in info.get("GeometricDistortionParams", [])]
    cvals = [_exiftool_ints(v)
             for v in info.get("ChromaticAberrationParams", [])]
    vvals = [_exiftool_ints(v) for v in info.get("VignettingParams", [])]
    for d in dvals:
        for c in cvals:
            for v in vvals:
                if ((len(d), len(c), len(v)) in ((19, 29, 19), (23, 31, 23))):
                    return "fuji"
    return None


def detect_lens_application(input_path, lens_profile, lens_camera=""):
    """darktable の lens モジュールで実際に使われる補正方式を推定する。

    戻り値は "none" / "embedded" / "lensfun" / "unknown"。
    """
    if lens_profile == "none":
        return "none"
    exiftool = shutil.which("exiftool")
    if not exiftool:
        return "unknown"
    info = _exiftool_lens_info(input_path, exiftool)
    if info is None:
        return "unknown"
    if lens_profile in ("auto", "embedded"):
        if _has_embedded_lens_correction(input_path, exiftool, info):
            return "embedded"
        maker = _exiftool_scalar(info, "Make")
        model = _exiftool_scalar(info, "Model")
        lens_model = _exiftool_scalar(info, "LensModel")
    else:
        maker = _exiftool_scalar(info, "Make")
        model = lens_camera or _exiftool_scalar(info, "Model")
        lens_model = lens_profile
    if _lensfun_has_profile(maker, model, lens_model):
        return "lensfun"
    return "none"


# Sony CreativeStyle の近似値: (基本コントラスト, 基本彩度, 基本露出ブースト EV)。
# 撮影時の CreativeStyle は非公開のトーンカーブなので、ここでは既存の
# トーン操作 (EV/CONTRAST/SATURATION/SHADOWS/HIGHLIGHTS) で近似する。
_SONY_CREATIVE_STYLE_LOOKS = {
    "standard": (0.35, 1.00, 0.90),
    "adobe rgb": (0.35, 1.00, 0.90),
    "real": (0.35, 1.00, 0.90),
    "neutral": (0.25, 0.95, 0.90),
    "vivid": (0.55, 1.15, 0.90),
    "vivid 2": (0.55, 1.15, 0.90),
    "portrait": (0.25, 1.00, 0.90),
    "landscape": (0.45, 1.10, 0.90),
    "sunset": (0.35, 1.15, 0.90),
    "night view/portrait": (0.35, 1.00, 1.00),
    "nightview": (0.35, 1.00, 1.00),
    "night view": (0.35, 1.00, 1.00),
    "b&w": (0.45, 0.00, 0.90),
    "bw": (0.45, 0.00, 0.90),
    "sepia": (0.35, 0.00, 0.90),
    "clear": (0.45, 1.05, 0.90),
    "deep": (0.60, 1.05, 0.90),
    "light": (0.20, 0.95, 0.90),
    "autumn leaves": (0.40, 1.15, 0.90),
    "autumnleaves": (0.40, 1.15, 0.90),
    "fl": (0.45, 1.00, 0.90),
    "in": (0.15, 0.90, 0.90),
    "sh": (0.25, 1.05, 0.95),
}


def _camera_int(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(round(value))
    try:
        return int(round(float(str(value).strip().split()[0])))
    except (TypeError, ValueError, IndexError):
        return default


def _sony_dro_look(value):
    """DynamicRangeOptimizer の値から (EV加算, シャドウ, ハイライト, 名前) を得る。"""
    code = _camera_int(value, 0)
    if code == 1:  # Standard
        return 0.15, 20.0, -4.0, "Standard"
    if code in (2, 3):  # Advanced Auto / Auto
        return 0.45, 48.0, -13.0, "Auto"
    if 8 <= code <= 12:  # Advanced Lv1..Lv5
        level = code - 7
        return 0.09 * level, 10.0 * level, -2.6 * level, "Lv%d" % level
    if 16 <= code <= 20:  # Lv1..Lv5
        level = code - 15
        return 0.09 * level, 10.0 * level, -2.6 * level, "Lv%d" % level
    if code == 0:
        return 0.0, 0.0, 0.0, "Off"
    return 0.0, 0.0, 0.0, "Unknown(%d)" % code


def _camera_warn(message):
    print("%s: 警告: %s" % (globals().get("PROG", "dt-ultrahdr"), message),
          file=sys.stderr)


def resolve_camera_look(input_path, camera_look, explicit_names, verbose=False):
    """Sony のカメラ設定を読み、既存トーン操作への近似値を返す。

    CAMERA_LOOK=off なら None。explicit_names に含まれるオプションは
    ユーザー指定を優先するため updates に含めない。
    カメラ JPEG の完全再現ではなく、DRO と CreativeStyle の近似。
    """
    mode = (camera_look or "off").strip().lower()
    if mode == "off":
        return None
    exiftool = shutil.which("exiftool")
    if not exiftool:
        if mode == "sony":
            _camera_warn("exiftool がないため CAMERA_LOOK=%s を適用しません" % mode)
        else:
            log(verbose, "exiftool がないため CAMERA_LOOK=auto を適用しません")
        return None
    cmd = [
        exiftool, "-j", "-s", "-n",
        "-Make", "-DynamicRangeOptimizer", "-CreativeStyle",
        "-Contrast", "-Saturation", "-Sharpness", "-Brightness",
        "-PictureProfile", "-PictureEffect", input_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            info = None
        else:
            info = json.loads(res.stdout)
            info = info[0] if isinstance(info, list) and info else None
    except (OSError, ValueError, TypeError):
        info = None
    if info is None:
        if mode == "sony":
            _camera_warn("Sony のカメラ設定を読み取れないため CAMERA_LOOK=%s を適用しません"
                         % mode)
        else:
            log(verbose, "Sony のカメラ設定が無いため CAMERA_LOOK=auto を適用しません")
        return None
    make = str(info.get("Make", "")).strip()
    if not make.upper().startswith("SONY"):
        if mode == "sony":
            _camera_warn("Sony 以外のカメラのため CAMERA_LOOK=%s を適用しません" % mode)
        else:
            log(verbose, "Sony 以外のカメラのため CAMERA_LOOK=auto を適用しません")
        return None
    dro_raw = info.get("DynamicRangeOptimizer")
    style_raw = info.get("CreativeStyle")
    if dro_raw is None and style_raw is None:
        if mode == "sony":
            _camera_warn("Sony の DRO/CreativeStyle が見つからないため "
                         "CAMERA_LOOK=%s を適用しません" % mode)
        else:
            log(verbose, "Sony の DRO/CreativeStyle が無いため CAMERA_LOOK=auto を適用しません")
        return None

    style = str(style_raw).strip() if style_raw is not None else "Standard"
    style_key = style.lower()
    if style_key not in _SONY_CREATIVE_STYLE_LOOKS:
        message = "未対応の CreativeStyle=%s を Standard 相当で近似します" % style
        if mode == "sony":
            _camera_warn(message)
        else:
            log(verbose, message)
        style_key = "standard"
    base_contrast, base_saturation, style_ev = _SONY_CREATIVE_STYLE_LOOKS[style_key]
    contrast_adj = _camera_int(info.get("Contrast"), 0)
    saturation_adj = _camera_int(info.get("Saturation"), 0)
    contrast = base_contrast + max(-5, min(5, contrast_adj)) * 0.12
    contrast = max(0.0, min(2.0, contrast))
    if base_saturation <= 0.0:
        saturation = 0.0
    else:
        saturation = base_saturation + max(-5, min(5, saturation_adj)) * 0.06
        saturation = max(0.0, min(2.0, saturation))
    dro_ev, shadows, highlights, dro_name = _sony_dro_look(dro_raw)
    ev_add = style_ev + dro_ev

    pp = _camera_int(info.get("PictureProfile"), 0)
    if pp not in (0, 1, 3, 4, 5, 6, 7, 8, 9, 36):
        _camera_warn("PictureProfile=%s は未対応のため Standard 相当で近似します" % pp)
    pe = _camera_int(info.get("PictureEffect"), 0)
    if pe:
        _camera_warn("PictureEffect=%s は未対応のため無視します" % pe)

    if verbose:
        log(True, "Sony カメラ設定: DRO=%s(%s), CreativeStyle=%s, "
            "Contrast=%s, Saturation=%s, Sharpness=%s, Brightness=%s"
            % (dro_name, dro_raw, style, info.get("Contrast"),
               info.get("Saturation"), info.get("Sharpness"),
               info.get("Brightness")))
    updates = {}
    if "EXPOSURE_EV" not in explicit_names:
        updates["ev_delta"] = ev_add
    if "CONTRAST" not in explicit_names:
        updates["contrast"] = contrast
    if "SATURATION" not in explicit_names:
        updates["saturation"] = saturation
    if "SHADOWS" not in explicit_names:
        updates["shadows"] = shadows
    if "HIGHLIGHTS" not in explicit_names:
        updates["highlights"] = highlights
    return {
        "mode": mode,
        "applied": "sony",
        "style": style,
        "dro_name": dro_name,
        "dro_code": dro_raw,
        "ev_add": ev_add,
        "contrast": contrast,
        "saturation": saturation,
        "shadows": shadows,
        "highlights": highlights,
        "updates": updates,
    }


def build_params_comment(output_mode, ev, local_tone, contrast, saturation,
                         lens_profile, lens_camera, lens_applied,
                         hdr_max_nits, max_dim, jpeg_quality,
                         gainmap_quality, gainmap_scale,
                         hdr_auto=False, hdr_effective_nits=None,
                         shadows=0.0, highlights=0.0, whites=0.0, blacks=0.0,
                         clarity=0.0, dehaze=0.0,
                         wb_temperature="auto", wb_tint=1.0,
                         noise_reduction=0.0, nr_edge=50.0, nr_color=50.0,
                         camera_look="off", camera_look_applied="off",
                         camera_style="", camera_dro=""):
    """出力 JPEG の EXIF UserComment に記録する適用オプション (key=value,...)。"""
    hdr_params = [("hdr_max_nits", "auto" if hdr_auto else float(hdr_max_nits))]
    if hdr_auto and hdr_effective_nits is not None:
        hdr_params.append(("hdr_max_nits_effective", float(hdr_effective_nits)))
    if wb_temperature == "auto":
        wb_param = ("wb_temperature", "auto")
    else:
        wb_param = ("wb_temperature", float(wb_temperature))
    params = [
        ("tool", "dt-ultrahdr"),
        ("format", 1),
        ("output_mode", output_mode),
        ("exposure_ev", float(ev)),
        ("local_tone_strength", float(local_tone)),
        ("contrast", float(contrast)),
        ("saturation", float(saturation)),
        ("shadows", float(shadows)),
        ("highlights", float(highlights)),
        ("whites", float(whites)),
        ("blacks", float(blacks)),
        ("clarity", float(clarity)),
        ("dehaze", float(dehaze)),
        wb_param,
        ("wb_tint", float(wb_tint)),
        ("noise_reduction", float(noise_reduction)),
        ("nr_edge", float(nr_edge)),
        ("nr_color", float(nr_color)),
        ("lens_profile", lens_profile),
        ("lens_camera", lens_camera),
        ("lens_applied", lens_applied),
        *hdr_params,
        ("max_dim", int(max_dim)),
        ("jpeg_quality", int(jpeg_quality)),
        ("gainmap_quality", int(gainmap_quality)),
        ("gainmap_scale", int(gainmap_scale)),
    ]
    if str(camera_look or "off").strip().lower() != "off":
        # CAMERA_LOOK=off では従来と同じ UserComment を保つ。
        params.extend([
            ("camera_look", camera_look),
            ("camera_look_applied", camera_look_applied),
            ("camera_style", camera_style),
            ("camera_dro", camera_dro),
        ])
    return ",".join("%s=%s" % (k, v) for k, v in params)


# Sony メーカーノートの PreviewImageSize (0xb02c) は通常 Permanent 扱いで
# exiftool から削除できないため、このタグだけ削除可能にする設定。
EXIFTOOL_UNLOCK_CONFIG = """%Image::ExifTool::UserDefined = (
    'Image::ExifTool::Sony::Main' => {
        0xb02c => {
            Name => 'PreviewImageSize',
            Writable => 'int32u',
            Count => 2,
            Permanent => 0,
            ValueConv => 'join(" ", reverse split(" ", $val))',
            ValueConvInv => 'join(" ", reverse split(" ", $val))',
            PrintConv => '$val =~ tr/ /x/; $val',
            PrintConvInv => '$val =~ tr/x/ /; $val',
        },
    },
);
1;
"""


def copy_exif(input_path, output_path, W, H, verbose=False, comment=None,
              config_path=None):
    """元 RAW の EXIF/GPS/メーカーノートを出力 JPEG にコピーする。

    出力画像は向き補正済みなので Orientation は 1 にし、画像サイズと
    ICC プロファイル使用を示す ColorSpace を出力に合わせて上書きする。
    適用オプションは UserComment に key=value,... 形式で記録する。
    """
    exiftool = shutil.which("exiftool")
    if not exiftool:
        print("%s: 警告: exiftool が見つからないため EXIF を付与しません"
              % PROG, file=sys.stderr)
        return False
    if not input_path:
        return False
    base_cmd = [exiftool]
    if config_path:
        base_cmd += ["-config", config_path]
    cmd = base_cmd + [
        "-overwrite_original",
        "-TagsFromFile", input_path,
        "-EXIF:all", "-GPS:all",
        # Sony IDC による ARW の編集履歴 (SonyIDC / Version*) は不要。
        "--SonyIDC:all", "--IDC_IFD", "--IDC2_IFD",
        # RAW 内蔵プレビュー/サムネイルと印刷用 PrintIM は不要。
        "--PreviewImage", "--PreviewImageStart", "--PreviewImageLength",
        "--ThumbnailImage", "--ThumbnailOffset", "--ThumbnailLength",
        "--PrintIM",
        "--ImageWidth", "--ImageHeight",
        "-Orientation#=1",
        "-ExifImageWidth=%d" % W,
        "-ExifImageHeight=%d" % H,
        "-ColorSpace=Uncalibrated",
    ]
    if comment:
        cmd.append("-UserComment=" + comment)
    cmd.append(output_path)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip()
        die("EXIF のコピーに失敗しました: %s" % msg)
    if config_path:
        # プレビュー画像を含めないので、そのサイズ情報タグも削除する。
        res = subprocess.run(
            base_cmd + ["-overwrite_original", "-PreviewImageSize=", output_path],
            capture_output=True, text=True)
        if res.returncode != 0:
            msg = (res.stderr or res.stdout).strip()
            die("EXIF の整理に失敗しました: %s" % msg)
    log(verbose, "EXIF をコピーしました (Orientation=1, %dx%d, ColorSpace=Uncalibrated)"
        % (W, H))
    return True


# --------------------------------------------------------------- tone map
def process(args):
    verbose = bool(args.verbose)
    pfm = PfmReader(args.pfm)
    try:
        FW, FH = pfm.w, pfm.h
        cx, cy, CW, CH = get_crop_rect(
            getattr(args, "input_path", None), FW, FH, verbose)
        log(verbose, "シーンリニア PFM: %dx%d -> 出力 %dx%d (クロップ原点 %d,%d)"
            % (FW, FH, CW, CH, cx, cy))

        ev_scale = np.float32(2.0 ** args.ev)
        pivot = np.float32(math.log2(0.18))
        eps = np.float32(1e-4)
        hdr_auto = bool(getattr(args, "hdr_auto", False))
        gainmap_scale = int(getattr(args, "gainmap_scale", 1))
        chunk_rows = 128
        if hdr_auto and gainmap_scale > 1:
            # ゲインマップのブロック境界とチャンク境界を揃える
            chunk_rows = ((chunk_rows + gainmap_scale - 1) // gainmap_scale) * gainmap_scale
        luma_r = np.float32(0.22897456)   # Display P3 D65 の輝度係数
        luma_g = np.float32(0.69173852)
        luma_b = np.float32(0.07928691)

        local_tone = float(args.local_tone)
        clarity = float(getattr(args, "clarity", 0.0))
        dehaze = float(getattr(args, "dehaze", 0.0))
        shadows = float(getattr(args, "shadows", 0.0))
        highlights = float(getattr(args, "highlights", 0.0))
        whites = float(getattr(args, "whites", 0.0))
        blacks = float(getattr(args, "blacks", 0.0))
        noise_reduction = float(getattr(args, "noise_reduction", 0.0))
        nr_edge = float(getattr(args, "nr_edge", 50.0))
        nr_color = float(getattr(args, "nr_color", 50.0))
        if noise_reduction > 0.0:
            nr_scale = max(FW, FH) / 1024.0
            r_luma = max(1, int(round(2.0 * nr_scale)))
            r_chroma = max(1, int(round(3.0 * nr_scale)))
            nr_halo = 2 * max(r_luma, r_chroma)
            log(verbose, "ノイズ軽減: 強度=%.0f, エッジ=%.0f, 色=%.0f, 半径=%d/%d"
                % (noise_reduction, nr_edge, nr_color, r_luma, r_chroma))
        else:
            r_luma = r_chroma = nr_halo = 0

        # パス1: ローカル系の補正 (ローカルトーン/明瞭度/かすみ除去) が
        # 有効なときだけ、低解像度の RGB と log 輝度を作る。既定では
        # 全解像度の追加バッファを確保しない。
        base = None
        clarity_base = None
        dehaze_inv = None
        dehaze_a = None
        if local_tone > 0.0 or clarity != 0.0 or dehaze > 0.0:
            # 低解像度マップは長辺 512 程度。PFM を分割してブロック平均する。
            bs = max(1, int(math.ceil(max(FW, FH) / 512.0)))
            sw = (FW + bs - 1) // bs
            sh = (FH + bs - 1) // bs
            small_rgb = np.zeros((sh, sw, 3), dtype=np.float32)
            pre_rows = max(1, 128 // bs) * bs
            pad_w = sw * bs - FW
            for y0 in range(0, FH, pre_rows):
                y1 = min(FH, y0 + pre_rows)
                X = pfm.read_rows(y0, y1)
                if args.ev != 0.0:
                    X *= ev_scale
                np.maximum(X, np.float32(0.0), out=X)
                h = y1 - y0
                pad_h = (-h) % bs
                if pad_h or pad_w:
                    Xp = np.pad(X, ((0, pad_h), (0, pad_w), (0, 0)),
                                mode="edge")
                else:
                    Xp = X
                nb = (h + pad_h) // bs
                blocks = Xp.reshape(nb, bs, sw, bs, 3).mean(
                    axis=(1, 3), dtype=np.float32)
                small_rgb[y0 // bs:y0 // bs + nb] = blocks
                del X, Xp, blocks

            # かすみ除去: 暗チャンネルプライアを低解像度で推定する。
            if dehaze > 0.0:
                dark0 = small_rgb.min(axis=2)
                r = max(1, int(round(max(sw, sh) / 72.0)))
                padded = np.pad(dark0, r, mode="edge")
                dc0 = np.full_like(dark0, np.float32(np.inf))
                for dy in range(2 * r + 1):
                    for dx in range(2 * r + 1):
                        np.minimum(dc0, padded[dy:dy + sh, dx:dx + sw],
                                   out=dc0)
                thresh = float(np.percentile(dc0, 99.9))
                mask = dc0 >= thresh
                if not np.any(mask):
                    mask = dc0 >= float(dc0.max())
                a_est = small_rgb[mask].mean(axis=0).astype(np.float32)
                a_est = np.maximum(a_est, np.float32(1e-4))
                ratio = small_rgb / a_est[None, None, :]
                darkn = ratio.min(axis=2)
                padded = np.pad(darkn, r, mode="edge")
                dcn = np.full_like(darkn, np.float32(np.inf))
                for dy in range(2 * r + 1):
                    for dx in range(2 * r + 1):
                        np.minimum(dcn, padded[dy:dy + sh, dx:dx + sw],
                                   out=dcn)
                t = np.float32(1.0) - np.float32(0.95) * dcn
                np.clip(t, np.float32(0.10), np.float32(1.0), out=t)
                t = blur_lowres(t, max(1.0, max(sw, sh) / 250.0))
                np.clip(t, np.float32(0.10), np.float32(1.0), out=t)
                dehaze_a = a_est
                # ローカル系の基準はかすみ除去後の低解像度画像から作る。
                s = np.float32(dehaze / 100.0)
                inv = np.float32(1.0) / t
                m = np.float32(1.0) + s * (inv - np.float32(1.0))
                cs = s * (np.float32(1.0) - inv)
                small_rgb = np.maximum(
                    small_rgb * m[..., None]
                    + cs[..., None] * a_est[None, None, :],
                    np.float32(0.0))
                dehaze_inv = resize_f32(inv, (FW, FH), BICUBIC)
                del (dark0, padded, dc0, mask, ratio, darkn, dcn, t, inv,
                     m, cs)
                log(verbose, "かすみ除去: A=(%.4g,%.4g,%.4g), 低解像度=%dx%d"
                    % (a_est[0], a_est[1], a_est[2], sw, sh))

            small_y = (luma_r * small_rgb[..., 0]
                       + luma_g * small_rgb[..., 1]
                       + luma_b * small_rgb[..., 2])
            np.maximum(small_y, eps, out=small_y)
            np.log2(small_y, out=small_y)
            small_log = small_y
            del small_rgb, small_y
            smax = float(max(sw, sh))
            if local_tone > 0.0:
                sigma = max(1.0, 10.0 * smax / 384.0)
                small = blur_lowres(small_log, sigma)
                base = resize_f32(small, (FW, FH), BICUBIC)
                del small
                log(verbose, "ローカルトーン基準: %dx%d, sigma=%.2f, 係数=%.3f"
                    % (sw, sh, sigma, local_tone * 0.70))
            if clarity != 0.0:
                sigma = max(0.8, 2.0 * smax / 512.0)
                small = blur_lowres(small_log, sigma)
                clarity_base = resize_f32(small, (FW, FH), BICUBIC)
                del small
                log(verbose, "明瞭度基準: %dx%d, sigma=%.2f" % (sw, sh, sigma))
            del small_log

        tone_coeff = np.float32(local_tone * 0.70)
        tone_lo = np.float32(-1.0 * local_tone)
        tone_hi = np.float32(1.5 * local_tone)
        sdr_knee = np.float32(0.70)
        hdr_max = np.float32(args.hdr_max)
        sdr_white_nits = np.float32(203.0)
        hdr_peak_nits = 0.0
        hdr_raw_peak_nits = 0.0

        is_hdr10 = args.mode == "hdr10"
        out8 = None if is_hdr10 else np.empty((CH, CW, 3), dtype=np.uint8)
        hdr_f = open(args.out_hdr, "wb") if args.mode == "ultrahdr" else None
        png_w = Png16Writer(args.out_hdr10, CW, CH) if is_hdr10 else None
        try:
            chunk_ranges = [
                (oy0, min(CH, oy0 + chunk_rows))
                for oy0 in range(0, CH, chunk_rows)
            ]
            workers = int(getattr(args, "threads", 1) or 1)
            workers = max(1, min(workers, len(chunk_ranges)))
            parallel_png = is_hdr10 and workers > 1
            if verbose:
                log(True, "トーンマップ並列度: %d スレッド (%d チャンク)"
                    % (workers, len(chunk_ranges)))

            def process_chunk(oy0, oy1):
                py0 = cy + oy0
                py1 = cy + oy1
                chunk_peak = 0.0
                chunk_raw_peak = 0.0
                packed_bytes = None
                if noise_reduction > 0.0:
                    # guided filter は半径の 2 倍の余白が必要。PFM から
                    # 余白付きで読み、中央の出力範囲だけを取り出す。
                    ey0 = py0 - nr_halo
                    ey1 = py1 + nr_halo
                    sy0 = max(0, ey0)
                    sy1 = min(FH, ey1)
                    Xb = pfm.read_rows(sy0, sy1)
                    top_pad = sy0 - ey0
                    bot_pad = ey1 - sy1
                    if top_pad or bot_pad:
                        Xb = np.pad(Xb, ((top_pad, bot_pad), (0, 0), (0, 0)),
                                    mode="edge")
                    ex0 = cx - nr_halo
                    ex1 = cx + CW + nr_halo
                    sx0 = max(0, ex0)
                    sx1 = min(FW, ex1)
                    Xb = Xb[:, sx0:sx1, :]
                    left_pad = sx0 - ex0
                    right_pad = ex1 - sx1
                    if left_pad or right_pad:
                        Xb = np.pad(Xb, ((0, 0), (left_pad, right_pad), (0, 0)),
                                    mode="edge")
                    if args.ev != 0.0:
                        Xb *= ev_scale
                    np.maximum(Xb, np.float32(0.0), out=Xb)
                    Xb = denoise_rgb(
                        Xb, noise_reduction, nr_edge, nr_color,
                        r_luma, r_chroma)
                    X = Xb[nr_halo:nr_halo + (py1 - py0),
                           nr_halo:nr_halo + CW, :].copy()
                    del Xb
                else:
                    X = pfm.read_rows(py0, py1)[:, cx:cx + CW, :]
                    if args.ev != 0.0:
                        X *= ev_scale
                    np.maximum(X, np.float32(0.0), out=X)

                # ---- かすみ除去: 低解像度の透過マップを全解像度に適用。
                if dehaze_inv is not None:
                    inv = dehaze_inv[py0:py1, cx:cx + CW]
                    s = np.float32(dehaze / 100.0)
                    X += (s * (inv - np.float32(1.0)))[..., None] * (
                        X - dehaze_a[None, None, :])
                    np.maximum(X, np.float32(0.0), out=X)
                    del inv

                # ---- Imaging Edge 相当のトーン調整 (Shadows / Highlights /
                # Whites / Blacks) と明瞭度 (Clarity)。輝度 (log2) に対して
                # 補正量を求め、RGB 共通のゲインとして適用する (色相を保つ)。
                if (shadows != 0.0 or highlights != 0.0 or whites != 0.0
                        or clarity != 0.0):
                    y = (luma_r * X[..., 0] + luma_g * X[..., 1]
                         + luma_b * X[..., 2])
                    np.maximum(y, eps, out=y)
                    np.log2(y, out=y)
                    delta = np.zeros_like(y)
                    if shadows != 0.0:
                        up = np.clip((y + np.float32(8.5)) * np.float32(0.25),
                                     np.float32(0.0), np.float32(1.0))
                        down = np.clip((np.float32(0.0) - y) * np.float32(0.4),
                                       np.float32(0.0), np.float32(1.0))
                        m = up * up * (np.float32(3.0) - np.float32(2.0) * up)
                        m *= down * down * (np.float32(3.0) - np.float32(2.0) * down)
                        delta += np.float32(shadows / 100.0 * 0.7) * m
                        del up, down, m
                    if highlights != 0.0:
                        m = np.clip((y + np.float32(2.5)) * np.float32(1.0 / 3.0),
                                    np.float32(0.0), np.float32(1.0))
                        m = m * m * (np.float32(3.0) - np.float32(2.0) * m)
                        delta += np.float32(highlights / 100.0 * 0.7) * m
                        del m
                    if whites != 0.0:
                        m = np.clip((y + np.float32(1.5)) * np.float32(0.4),
                                    np.float32(0.0), np.float32(1.0))
                        m = m * m * (np.float32(3.0) - np.float32(2.0) * m)
                        delta += np.float32(whites / 100.0 * 0.7) * m
                        del m
                    if clarity != 0.0:
                        detail = y - clarity_base[py0:py1, cx:cx + CW]
                        np.clip(detail, np.float32(-4.0), np.float32(4.0),
                                out=detail)
                        detail *= np.float32(clarity / 100.0 * 0.5)
                        np.clip(detail, np.float32(-0.75), np.float32(0.75),
                                out=detail)
                        delta += detail
                        del detail
                    np.clip(delta, np.float32(-4.0), np.float32(4.0), out=delta)
                    np.exp2(delta, out=delta)
                    X *= delta[..., None]
                    del y, delta

                if args.local_tone > 0.0:
                    delta = (pivot - base[py0:py1, cx:cx + CW]) * tone_coeff
                    np.clip(delta, tone_lo, tone_hi, out=delta)
                    gain = np.exp2(delta)
                    X *= gain[..., None]
                    del delta, gain

                # ---- 彩度: リニア P3 の明度を保って色差を拡大/縮小する。
                if args.saturation != 1.0:
                    y = (luma_r * X[..., 0] + luma_g * X[..., 1]
                         + luma_b * X[..., 2])
                    sat = np.float32(args.saturation)
                    X += (sat - np.float32(1.0)) * (X - y[..., None])
                    np.maximum(X, np.float32(0.0), out=X)
                    del y

                # ---- コントラスト: 18% グレーを軸にした 2 次元 S カーブ。
                if args.contrast != 0.0:
                    c = np.float32(args.contrast)
                    a = np.float32(1.0) + np.float32(0.6) * c
                    b = np.float32(1.0) - np.float32(0.1) * c
                    curve_pivot = np.float32(0.18)
                    lo = np.minimum(X, curve_pivot) / curve_pivot
                    hi = ((np.maximum(X, curve_pivot) - curve_pivot)
                          / (np.float32(1.0) - curve_pivot))
                    np.power(lo, a, out=lo)
                    np.power(hi, b, out=hi)
                    X = np.where(X <= curve_pivot, curve_pivot * lo,
                                 curve_pivot
                                 + (np.float32(1.0) - curve_pivot) * hi)
                    del c, a, b, curve_pivot, lo, hi

                # ---- 黒レベル: リニア RGB にオフセットを加減して黒を持ち上げる /
                # 潰す (Imaging Edge の Blacks に相当)。乗算ゲインでは 0 が
                # 0 のままになるため、加算で黒基準を動かす。
                if blacks != 0.0:
                    X += np.float32(blacks / 100.0 * 0.004)
                    if blacks < 0.0:
                        np.maximum(X, np.float32(0.0), out=X)

                # ---- HDR10 側: リニア Display P3 -> リニア BT.2020 に変換し、
                # 絶対輝度 (SDR 白 = 203 nit) にして PQ 符号化 (16bit RGB)。
                # Display P3 の色域外は BT.2020 変換で負になり得るので 0 でクリップ。
                if is_hdr10:
                    r = X[..., 0]
                    g = X[..., 1]
                    b = X[..., 2]
                    conv = np.empty_like(X)
                    conv[..., 0] = (np.float32(0.75383303) * r
                                    + np.float32(0.19859737) * g
                                    + np.float32(0.04756960) * b)
                    conv[..., 1] = (np.float32(0.04574385) * r
                                    + np.float32(0.94177722) * g
                                    + np.float32(0.01247893) * b)
                    conv[..., 2] = (np.float32(-0.00121034) * r
                                    + np.float32(0.01760172) * g
                                    + np.float32(0.98360862) * b)
                    np.maximum(conv, np.float32(0.0), out=conv)
                    nits = conv * sdr_white_nits
                    np.clip(nits, np.float32(0.0), hdr_max, out=nits)
                    peak = float(nits.max())
                    nits *= np.float32(1.0 / 10000.0)
                    pq = pq_oetf(nits)
                    codes16 = np.floor(
                        pq * np.float32(65535.0) + np.float32(0.5))
                    np.clip(codes16, np.float32(0.0), np.float32(65535.0),
                            out=codes16)
                    del r, g, b, conv, nits, pq, X
                    payload = codes16.astype(np.uint16)
                    del codes16
                    if parallel_png:
                        payload = Png16Writer.encode_segment(
                            payload, CW, oy1 == CH)
                    return (oy0, oy1, None, None, payload, peak, 0.0)

                # ---- HDR 側: 絶対輝度 (SDR 白 = 203 nit) に直し、
                # HDR_MAX_NITS でクリップして PQ に符号化 (RGBA1010102)。
                if args.mode == "ultrahdr":
                    nits = X * sdr_white_nits
                    np.clip(nits, np.float32(0.0), hdr_max, out=nits)
                    if hdr_auto and gainmap_scale <= 1:
                        peak = float(nits.max())
                        if peak > chunk_peak:
                            chunk_peak = peak
                    nits *= np.float32(1.0 / 10000.0)
                    pq = pq_oetf(nits)
                    codes = np.floor(pq * np.float32(1023.0) + np.float32(0.5))
                    np.clip(codes, np.float32(0.0), np.float32(1023.0), out=codes)
                    if hdr_auto:
                        raw_peak = float(nits.max()) * 10000.0
                        if raw_peak > chunk_raw_peak:
                            chunk_raw_peak = raw_peak
                    if hdr_auto and gainmap_scale > 1:
                        # ultrahdr_app はゲインマップを scale x scale の
                        # 平均値から作るため、同じブロック平均で実効ピークを測る。
                        rows = codes.shape[0]
                        br = (rows // gainmap_scale) * gainmap_scale
                        bc = (CW // gainmap_scale) * gainmap_scale
                        if br > 0 and bc > 0:
                            block = codes[:br, :bc, :].reshape(
                                br // gainmap_scale, gainmap_scale,
                                bc // gainmap_scale, gainmap_scale, 3).mean(axis=(1, 3))
                            block_nits = pq_eotf(block * np.float32(1.0 / 1023.0)) \
                                * np.float32(10000.0)
                            peak = float(block_nits.max())
                            if peak > chunk_peak:
                                chunk_peak = peak
                            del block, block_nits
                    codes = codes.astype(np.uint32)
                    packed = (
                        codes[..., 0]
                        | (codes[..., 1] << np.uint32(10))
                        | (codes[..., 2] << np.uint32(20))
                        | np.uint32(3 << 30)
                    )
                    packed_bytes = packed.astype("<u4").tobytes()
                    del nits, pq, codes, packed

                # ---- SDR ベース: ニー 0.70、漸近線 1.0 の有理関数ショルダー。
                denom = X + np.float32(1.0) - np.float32(2.0) * sdr_knee
                np.maximum(denom, np.float32(1.0) - sdr_knee, out=denom)
                shoulder = sdr_knee + (np.float32(1.0) - sdr_knee) * (X - sdr_knee) / denom
                disp = np.where(X <= sdr_knee, X, shoulder)
                np.clip(disp, np.float32(0.0), np.float32(1.0), out=disp)
                del denom, shoulder

                if args.mode == "srgb":
                    # リニア Display P3 -> リニア sRGB に変換してから色域外をクリップ。
                    r = disp[..., 0]
                    g = disp[..., 1]
                    b = disp[..., 2]
                    conv = np.empty_like(disp)
                    conv[..., 0] = np.float32(1.22494018) * r - np.float32(0.22494018) * g
                    conv[..., 1] = np.float32(-0.04205695) * r + np.float32(1.04205695) * g
                    conv[..., 2] = (np.float32(-0.01963755) * r
                                    - np.float32(0.07863605) * g
                                    + np.float32(1.09827360) * b)
                    np.clip(conv, np.float32(0.0), np.float32(1.0), out=conv)
                    disp = conv
                    del r, g, b, conv

                srgb = srgb_oetf(disp)
                out_chunk = np.floor(
                    srgb * np.float32(255.0) + np.float32(0.5)
                ).astype(np.uint8)
                del X, disp, srgb
                return (oy0, oy1, out_chunk, packed_bytes, None,
                        chunk_peak, chunk_raw_peak)

            def iter_results():
                if workers <= 1:
                    for oy0, oy1 in chunk_ranges:
                        yield process_chunk(oy0, oy1)
                    return
                from collections import deque
                from concurrent.futures import ThreadPoolExecutor
                max_pending = workers * 2 + 2
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    pending = deque()
                    it = iter(chunk_ranges)
                    for r in it:
                        pending.append(pool.submit(process_chunk, r[0], r[1]))
                        if len(pending) >= max_pending:
                            break
                    while pending:
                        fut = pending.popleft()
                        try:
                            res = fut.result()
                        except BaseException:
                            for p in pending:
                                p.cancel()
                            raise
                        yield res
                        nxt = next(it, None)
                        if nxt is not None:
                            pending.append(
                                pool.submit(process_chunk, nxt[0], nxt[1]))

            for (oy0, oy1, out_chunk, packed,
                 png_payload, peak, raw_peak) in iter_results():
                if peak > hdr_peak_nits:
                    hdr_peak_nits = peak
                if raw_peak > hdr_raw_peak_nits:
                    hdr_raw_peak_nits = raw_peak
                if png_payload is not None:
                    if parallel_png:
                        seg, raw_len, adler = png_payload
                        png_w.write_segment(
                            seg, raw_len, adler, oy1 - oy0)
                    else:
                        png_w.write_rows(png_payload)
                    continue
                if packed is not None:
                    hdr_f.write(packed)
                if out_chunk is not None:
                    out8[oy0:oy1, :, :] = out_chunk
            if png_w is not None:
                png_w.finish(getattr(args, "comment", None))
        finally:
            if hdr_f is not None:
                hdr_f.close()
            if png_w is not None and not png_w.finished:
                png_w.close()

        del base, clarity_base, dehaze_inv, dehaze_a

        if is_hdr10:
            log(verbose, "保存しました %s (%dx%d, HDR10 PNG, ピーク=%.1f nit)"
                % (args.out_hdr10, CW, CH, hdr_peak_nits))
            return CW, CH, hdr_peak_nits

        with open(args.icc, "rb") as f:
            icc = f.read()
        # ベース JPEG は 4:2:2 (subsampling=1)。ICC をここで埋め込み、
        # ultrahdr_app がそのベース画像から ICC を引き継ぐ。
        Image.fromarray(out8).save(
            args.out_sdr,
            format="JPEG",
            quality=args.quality,
            subsampling=1,
            icc_profile=icc,
            optimize=False,
        )
        del out8
        log(verbose, "保存しました %s (%dx%d, 品質=%d, %s)"
            % (args.out_sdr, CW, CH, args.quality, args.mode))
        if hdr_auto and hdr_peak_nits <= 0.0:
            hdr_peak_nits = hdr_raw_peak_nits
        return CW, CH, hdr_peak_nits
    finally:
        pfm.close()


_WRITE_RETRY_ATTEMPTS = 5
_TRANSIENT_WRITE_ERRNOS = {
    getattr(errno, name) for name in (
        "ENOENT", "EIO", "ESTALE", "ETIMEDOUT", "EAGAIN",
        "ENOTCONN", "EHOSTUNREACH", "ENETUNREACH",
        "ECONNRESET", "ENETDOWN", "EHOSTDOWN")
    if hasattr(errno, name)
}


def _is_transient_write_error(exc):
    return isinstance(exc, OSError) and exc.errno in _TRANSIENT_WRITE_ERRNOS


def _warn_write_retry(dst, action, exc, delay, next_attempt):
    print("%s: 警告: 出力先 %s への%sに失敗しました (%s)。"
          "%.1f 秒後に再試行します (%d/%d)"
          % (PROG, dst, action, exc, delay, next_attempt,
             _WRITE_RETRY_ATTEMPTS), file=sys.stderr)


def write_output_file(src, dst):
    """最終画像を dst へ書き出す。

    同一ファイルシステムなら os.replace で原子的に置き換える。異なる場合は
    宛先ディレクトリ内の一時ファイルへコピーしてから rename するため、
    /tmp から CIFS への書き出しでも途中までのファイルが最終パスに残らない。
    CIFS で一時的に起きる ENOENT / ESTALE / ETIMEDOUT などは再試行する。
    """
    dst_abs = os.path.abspath(dst)
    dst_dir = os.path.dirname(dst_abs)

    for attempt in range(1, _WRITE_RETRY_ATTEMPTS + 1):
        try:
            os.replace(src, dst_abs)
            return
        except OSError as exc:
            if exc.errno == errno.EXDEV:
                break
            if (not _is_transient_write_error(exc)
                    or attempt >= _WRITE_RETRY_ATTEMPTS):
                raise
            delay = 0.5 * (2 ** (attempt - 1))
            _warn_write_retry(dst, "置き換え", exc, delay, attempt + 1)
            time.sleep(delay)

    tmp_path = None
    for attempt in range(1, _WRITE_RETRY_ATTEMPTS + 1):
        tmp_path = os.path.join(
            dst_dir, ".dt-ultrahdr.%d.%s.tmp"
            % (os.getpid(), os.urandom(6).hex()))
        created = False
        try:
            with open(src, "rb") as sf:
                with open(tmp_path, "xb") as df:
                    created = True
                    shutil.copyfileobj(sf, df, 1024 * 1024)
            break
        except OSError as exc:
            if created:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            tmp_path = None
            if (not _is_transient_write_error(exc)
                    or attempt >= _WRITE_RETRY_ATTEMPTS):
                raise
            delay = 0.5 * (2 ** (attempt - 1))
            _warn_write_retry(dst, "コピー", exc, delay, attempt + 1)
            time.sleep(delay)

    for attempt in range(1, _WRITE_RETRY_ATTEMPTS + 1):
        try:
            os.replace(tmp_path, dst_abs)
            return
        except OSError as exc:
            if (not _is_transient_write_error(exc)
                    or attempt >= _WRITE_RETRY_ATTEMPTS):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            delay = 0.5 * (2 ** (attempt - 1))
            _warn_write_retry(dst, "置き換え", exc, delay, attempt + 1)
            time.sleep(delay)


# --------------------------------------------------------------------- main
def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] in ("-h", "--help"):
        print(usage())
        return 0
    rest = parse_cli(list(argv))
    if len(rest) != 2:
        print(usage(), file=sys.stderr)
        return 2
    input_path, output_path = rest

    # 環境変数
    local_tone = env_float("LOCAL_TONE_STRENGTH", 0, 0, 1)
    contrast = env_float("CONTRAST", 1.0, 0, 2)
    saturation = env_float("SATURATION", 1.0, 0, 2)
    shadows = env_float("SHADOWS", 0, -100, 100)
    highlights = env_float("HIGHLIGHTS", 0, -100, 100)
    whites = env_float("WHITES", 0, -100, 100)
    blacks = env_float("BLACKS", 0, -100, 100)
    clarity = env_float("CLARITY", 0, -100, 100)
    dehaze = env_float("DEHAZE", 0, 0, 100)
    wb_raw = os.environ.get("WB_TEMPERATURE", "auto").strip()
    wb_tint = env_float("WB_TINT", 1.0, 0.135, 2.326)
    if wb_raw.lower() == "auto":
        wb_temperature = "auto"
        wb_temp_k = None
        if abs(wb_tint - 1.0) > 1e-9:
            die("WB_TINT は WB_TEMPERATURE に数値を指定したときだけ有効です")
    else:
        if wb_raw[-1:] in ("K", "k"):
            wb_raw = wb_raw[:-1]
        try:
            wb_temp_k = float(wb_raw)
        except ValueError:
            die("WB_TEMPERATURE は 'auto' または 1901..25000 の数値で指定してください "
                "(指定値: %s)" % wb_raw)
        if not (1901.0 <= wb_temp_k <= 25000.0):
            die("WB_TEMPERATURE は [1901, 25000] の範囲で指定してください "
                "(指定値: %s)" % wb_raw)
        wb_temperature = wb_temp_k
    noise_reduction = env_float("NOISE_REDUCTION", 0, 0, 100)
    nr_edge = env_float("NR_EDGE", 50, 0, 100)
    nr_color = env_float("NR_COLOR", 50, 0, 100)
    lens_profile = os.environ.get("LENS_PROFILE", "auto")
    lens_camera = os.environ.get("LENS_CAMERA", "")
    output_mode = os.environ.get("OUTPUT_MODE", "ultrahdr")
    hdr_raw = os.environ.get("HDR_MAX_NITS", "auto").strip()
    if hdr_raw.lower() == "auto":
        hdr_auto = True
        hdr_max_nits = 10000.0
    else:
        hdr_auto = False
        try:
            hdr_max_nits = float(hdr_raw)
        except ValueError:
            die("HDR_MAX_NITS は 'auto' または 203..10000 の数値で指定してください "
                "(指定値: %s)" % hdr_raw)
        if not (203.0 <= hdr_max_nits <= 10000.0):
            die("HDR_MAX_NITS は [203, 10000] の範囲で指定してください (指定値: %s)"
                % hdr_raw)
    gainmap_scale = env_int("GAINMAP_SCALE", 4, 1, 128)
    jpeg_quality = env_int("JPEG_QUALITY", 95, 1, 100)
    gainmap_quality = env_int("GAINMAP_QUALITY", 95, 1, 100)
    max_dim = env_int("MAX_DIM", 0, 0, 100000)
    keep_temp = env_flag("KEEP_TEMP", 0)
    verbose = env_flag("VERBOSE", 0)
    threads_raw = os.environ.get("THREADS", "")
    if threads_raw == "":
        threads = os.cpu_count() or 2
    else:
        try:
            threads = int(threads_raw, 10)
        except ValueError:
            die("THREADS は整数で指定してください (指定値: %s)" % threads_raw)
    if not (1 <= threads <= 1024):
        die("THREADS は [1, 1024] の整数で指定してください (指定値: %s)" % threads_raw)

    if output_mode not in ("ultrahdr", "srgb", "hdr10"):
        die("OUTPUT_MODE は 'ultrahdr'、'srgb'、'hdr10' を指定してください "
            "(指定値: %s)" % output_mode)
    if not os.path.isfile(input_path):
        die("入力ファイルが見つかりません: %s" % input_path)
    if os.path.abspath(input_path) == os.path.abspath(output_path):
        die("入力パスと出力パスは異なる必要があります")
    if os.path.isdir(output_path):
        die("出力パスがディレクトリになっています: %s" % output_path)
    out_dir = os.path.dirname(os.path.abspath(output_path))
    if not os.path.isdir(out_dir):
        die("出力先ディレクトリが存在しません: %s" % out_dir)

    # EXPOSURE_EV=auto: RAW の露出補正を exiftool で読む
    ev_raw = os.environ.get("EXPOSURE_EV", "auto")
    if ev_raw == "auto":
        exiftool = which("exiftool")
        ev = 0.0
        if exiftool:
            try:
                res = subprocess.run(
                    [exiftool, "-s3", "-n", "-ExposureCompensation", input_path],
                    capture_output=True, text=True, check=False)
                if res.returncode == 0 and res.stdout.strip():
                    ev = float(res.stdout.strip())
            except (OSError, ValueError):
                ev = 0.0
        else:
            print("%s: 警告: exiftool がないため EXPOSURE_EV=0 とします" % PROG,
                  file=sys.stderr)
    else:
        try:
            ev = float(ev_raw)
        except ValueError:
            die("EXPOSURE_EV は数値または auto で指定してください (指定値: %s)" % ev_raw)
    if not (-10.0 <= ev <= 10.0):
        die("EXPOSURE_EV は [-10, 10] の範囲で指定してください (指定値: %s)" % ev)

    # CAMERA_LOOK: Sony の DRO / CreativeStyle を既存のトーン操作へ近似反映。
    # 明示した環境変数はユーザー指定として上書きしない。
    camera_look = os.environ.get("CAMERA_LOOK", "off").strip().lower()
    if camera_look not in ("off", "auto", "sony"):
        die("CAMERA_LOOK は 'off'、'auto'、'sony' を指定してください "
            "(指定値: %s)" % os.environ.get("CAMERA_LOOK", ""))
    explicit_camera_opts = {
        name for name in ("CONTRAST", "SATURATION", "SHADOWS", "HIGHLIGHTS")
        if name in os.environ
    }
    if "EXPOSURE_EV" in os.environ and os.environ.get("EXPOSURE_EV") != "auto":
        explicit_camera_opts.add("EXPOSURE_EV")
    camera_info = resolve_camera_look(
        input_path, camera_look, explicit_camera_opts, verbose)
    if camera_info:
        updates = camera_info["updates"]
        if "ev_delta" in updates:
            ev += updates["ev_delta"]
        if "contrast" in updates:
            contrast = updates["contrast"]
        if "saturation" in updates:
            saturation = updates["saturation"]
        if "shadows" in updates:
            shadows = updates["shadows"]
        if "highlights" in updates:
            highlights = updates["highlights"]
        if not (-10.0 <= ev <= 10.0):
            die("CAMERA_LOOK 適用後の EXPOSURE_EV が [-10, 10] の範囲外になります "
                "(指定値: %s)" % ev)
    camera_look_applied = camera_info["applied"] if camera_info else "off"
    camera_style = camera_info["style"] if camera_info else ""
    camera_dro = camera_info["dro_name"] if camera_info else ""

    # 依存チェック
    if not which("darktable-cli"):
        die("darktable をインストールしてください")
    if output_mode == "ultrahdr":
        ultrahdr_app = os.environ.get("ULTRAHDR_APP", "")
        if ultrahdr_app:
            if not os.access(ultrahdr_app, os.X_OK):
                found = which(ultrahdr_app)
                if found:
                    ultrahdr_app = found
                else:
                    die("ULTRAHDR_APP が実行可能ファイルではありません: %s" % ultrahdr_app)
        else:
            for cand in ("ultrahdr_app", "/usr/local/bin/ultrahdr_app", "/usr/bin/ultrahdr_app"):
                found = which(cand)
                if found:
                    ultrahdr_app = found
                    break
            if not ultrahdr_app:
                die("ultrahdr_app が見つかりません。インストールするか "
                    "ULTRAHDR_APP=/path/to/ultrahdr_app を指定してください")
    else:
        ultrahdr_app = None

    tmp_root = os.environ.get("TMPDIR") or "/tmp"
    tmp = tempfile.mkdtemp(prefix="dt-ultrahdr.", dir=tmp_root)
    try:
        cfg = os.path.join(tmp, "cfg")
        os.makedirs(os.path.join(cfg, "color", "out"), exist_ok=True)

        def write_b64(name, data):
            with open(name, "wb") as f:
                f.write(base64.b64decode(data))

        linear_icc = os.path.join(cfg, "color", "out", "LinearP3.icc")
        test_p3_icc = os.path.join(tmp, "TestP3.icc")
        small_srgb_icc = os.path.join(tmp, "SmallSRGB.icc")
        write_b64(linear_icc, ICC_LINEAR_P3_B64)
        write_b64(test_p3_icc, ICC_TEST_P3_B64)
        write_b64(small_srgb_icc, ICC_SMALL_SRGB_B64)

        exiftool_config = os.path.join(tmp, "exiftool.config")
        with open(exiftool_config, "w", encoding="utf-8") as f:
            f.write(EXIFTOOL_UNLOCK_CONFIG)

        temperature_hex = None
        if wb_temp_k is not None:
            temperature_hex = darktable_temperature_hex(
                input_path, wb_temp_k, wb_tint, verbose)

        lens_lensfun_xmp = os.path.join(tmp, "lens_lensfun.xmp")
        lens_embedded_xmp = os.path.join(tmp, "lens_embedded.xmp")
        lens_none_xmp = os.path.join(tmp, "lens_none.xmp")
        with open(lens_lensfun_xmp, "w", encoding="utf-8") as f:
            f.write(build_xmp(XMP_LENSFUN, temperature_hex))
        with open(lens_embedded_xmp, "w", encoding="utf-8") as f:
            f.write(build_xmp(XMP_EMBEDDED, temperature_hex))
        with open(lens_none_xmp, "w", encoding="utf-8") as f:
            f.write(build_xmp(XMP_NONE, temperature_hex))

        input_for_dt = input_path
        if lens_profile in ("auto", "embedded"):
            # 内蔵補正メタデータを優先。無い場合は darktable が Lensfun に
            # フォールバックする (method=0, modified=0 の既定動作)。
            lens_xmp = lens_embedded_xmp
        elif lens_profile == "none":
            lens_xmp = lens_none_xmp
        else:
            exiftool = which("exiftool")
            if not exiftool:
                die("LENS_PROFILE にレンズ名を指定するには exiftool をインストールしてください")
            input_for_dt = os.path.join(tmp, "custom_lens.arw")
            cmd = [exiftool, "-q", "-q", "-o", input_for_dt,
                   "-LensModel=" + lens_profile]
            if lens_camera:
                cmd.append("-Model=" + lens_camera)
            cmd.append(input_path)
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0 or not os.path.exists(input_for_dt):
                if res.stderr:
                    print(res.stderr, file=sys.stderr)
                die("exiftool による LensModel の書き換えに失敗しました")
            lens_xmp = lens_lensfun_xmp

        # ---------------------------------------------------- darktable 現像
        scene_pfm = os.path.join(tmp, "scene.pfm")
        cmd = ["darktable-cli", input_for_dt, lens_xmp, scene_pfm]
        if max_dim > 0:
            cmd += ["--width", str(max_dim), "--height", str(max_dim)]
        cmd += [
            "--hq", "true",
            "--apply-custom-presets", "false",
            "--icc-type", "FILE",
            "--icc-file", linear_icc,
            "--core",
            "--configdir", cfg,
            "--library", ":memory:",
            "--disable-opencl",
            "-t", str(threads),
            # 撮影時 WB (as-shot) をそのまま適用する。指定しないと
            # darktable 5.x のシーン参照ワークフローになり、channelmixerrgb を
            # 使わない本スクリプトでは D65 基準の WB に置き換わってしまう。
            "--conf", "plugins/darkroom/workflow=none",
            # darktable 4.2.x では色順応の設定で as-shot WB を選ぶ。
            "--conf", "plugins/darkroom/chromatic-adaptation=legacy",
        ]
        log(verbose, "darktable-cli: %s -> シーンリニア P3 PFM (%s)"
            % (input_path, output_mode))
        if verbose:
            res = subprocess.run(cmd)
        else:
            log_path = os.path.join(tmp, "darktable.log")
            with open(log_path, "wb") as log_f:
                res = subprocess.run(cmd, stdout=log_f, stderr=subprocess.STDOUT)
            if res.returncode != 0:
                with open(log_path, "rb") as log_f:
                    sys.stderr.write(log_f.read().decode("utf-8", "replace"))
        if res.returncode != 0:
            die("darktable-cli が失敗しました")
        if not os.path.getsize(scene_pfm):
            die("darktable-cli が %s を出力しませんでした" % scene_pfm)

        lens_applied = detect_lens_application(
            input_path, lens_profile, lens_camera)
        log(verbose, "レンズ補正: 指定=%s, 適用=%s"
            % (lens_profile, lens_applied))

        # ------------------------------------------------- トーンマップ
        base_icc = test_p3_icc if output_mode == "ultrahdr" else small_srgb_icc
        base_jpg = os.path.join(tmp, "base.jpg")
        hdr_raw = os.path.join(tmp, "hdr.raw")
        hdr10_png = os.path.join(tmp, "hdr10.png")
        png_comment = None
        if output_mode == "hdr10":
            png_comment = build_params_comment(
                output_mode, ev, local_tone, contrast, saturation, lens_profile,
                lens_camera, lens_applied, hdr_max_nits, max_dim, jpeg_quality,
                gainmap_quality, gainmap_scale,
                hdr_auto=hdr_auto, hdr_effective_nits=None,
                shadows=shadows, highlights=highlights, whites=whites,
                blacks=blacks, clarity=clarity, dehaze=dehaze,
                wb_temperature=wb_temperature, wb_tint=wb_tint,
                noise_reduction=noise_reduction, nr_edge=nr_edge,
                nr_color=nr_color,
                camera_look=camera_look,
                camera_look_applied=camera_look_applied,
                camera_style=camera_style, camera_dro=camera_dro)
        if verbose:
            log(True, "トーンマップ (EV=%s, ローカルトーン=%s, コントラスト=%s, 彩度=%s, "
                "シャドウ=%s, ハイライト=%s, 白=%s, 黒=%s, 明瞭度=%s, かすみ=%s, "
                "WB=%sK tint=%s, NR=%s/%s/%s, 出力=%s)"
                % (ev, local_tone, contrast, saturation, shadows, highlights,
                   whites, blacks, clarity, dehaze, wb_temperature, wb_tint,
                   noise_reduction, nr_edge, nr_color, output_mode))
        args = SimpleNamespace(
            pfm=scene_pfm, out_sdr=base_jpg, out_hdr=hdr_raw,
            out_hdr10=hdr10_png, comment=png_comment,
            mode=output_mode, ev=ev, local_tone=local_tone, contrast=contrast,
            saturation=saturation, shadows=shadows, highlights=highlights,
            whites=whites, blacks=blacks, clarity=clarity, dehaze=dehaze,
            noise_reduction=noise_reduction, nr_edge=nr_edge,
            nr_color=nr_color,
            hdr_max=hdr_max_nits,
            hdr_auto=hdr_auto,
            gainmap_scale=gainmap_scale,
            quality=jpeg_quality, icc=base_icc, verbose=verbose,
            input_path=input_path, threads=threads,
        )
        try:
            W, H, hdr_peak_nits = process(args)
        except Exception as exc:
            if verbose:
                import traceback
                traceback.print_exc()
            else:
                print("%s: 処理エラー: %s" % (PROG, exc), file=sys.stderr)
            return 1

        hdr_effective_nits = None
        # ------------------------------------------------------- 最終出力
        if output_mode == "ultrahdr":
            final_jpg = os.path.join(tmp, "final.jpg")
            if hdr_auto:
                hdr_effective_nits = resolve_auto_nits(hdr_peak_nits)
                log(verbose, "HDR ピーク %.1f nit -> 上限 %g nit"
                    % (hdr_peak_nits, hdr_effective_nits))
            else:
                hdr_effective_nits = hdr_max_nits
            log(verbose, "ultrahdr_app: %dx%d, ゲインマップ縮小率=%d, "
                "HDR 上限=%g nit"
                % (W, H, gainmap_scale, hdr_effective_nits))
            encode_ultrahdr(
                ultrahdr_app, hdr_raw, base_jpg, W, H, gainmap_scale,
                gainmap_quality, hdr_effective_nits, final_jpg, tmp, verbose)
            final_file = final_jpg
        elif output_mode == "hdr10":
            if not os.path.exists(hdr10_png) or not os.path.getsize(hdr10_png):
                die("プロセッサが HDR10 PNG を作成しませんでした")
            log(verbose, "HDR10 ピーク %.1f nit" % hdr_peak_nits)
            final_file = hdr10_png
        else:
            if not os.path.getsize(base_jpg):
                die("プロセッサが出力 JPEG を作成しませんでした")
            final_file = base_jpg

        if output_mode != "hdr10":
            comment = build_params_comment(
                output_mode, ev, local_tone, contrast, saturation, lens_profile,
                lens_camera, lens_applied, hdr_max_nits, max_dim, jpeg_quality,
                gainmap_quality, gainmap_scale,
                hdr_auto=hdr_auto, hdr_effective_nits=hdr_effective_nits,
                shadows=shadows, highlights=highlights, whites=whites,
                blacks=blacks, clarity=clarity, dehaze=dehaze,
                wb_temperature=wb_temperature, wb_tint=wb_tint,
                noise_reduction=noise_reduction, nr_edge=nr_edge,
                nr_color=nr_color,
                camera_look=camera_look,
                camera_look_applied=camera_look_applied,
                camera_style=camera_style, camera_dro=camera_dro)
            copy_exif(input_path, final_file, W, H, verbose, comment,
                      exiftool_config)

        try:
            write_output_file(final_file, output_path)
        except OSError as exc:
            die("最終画像を %s へ書き出せませんでした: %s" % (output_path, exc))

        if output_mode == "ultrahdr":
            print("%s を書き出しました (%dx%d, Ultra HDR JPEG, Display P3, "
                  "EV=%s, ローカルトーン=%s, コントラスト=%s, 彩度=%s, レンズ=%s)"
                  % (output_path, W, H, ev, local_tone, contrast, saturation, lens_profile))
        elif output_mode == "hdr10":
            print("%s を書き出しました (%dx%d, HDR10 PNG (PQ/BT.2020, 16bit RGB), "
                  "ピーク=%.1f nit, EV=%s, ローカルトーン=%s, コントラスト=%s, "
                  "彩度=%s, レンズ=%s)"
                  % (output_path, W, H, hdr_peak_nits, ev, local_tone,
                     contrast, saturation, lens_profile))
        else:
            print("%s を書き出しました (%dx%d, sRGB SDR JPEG, "
                  "EV=%s, ローカルトーン=%s, コントラスト=%s, 彩度=%s, レンズ=%s)"
                  % (output_path, W, H, ev, local_tone, contrast, saturation, lens_profile))
        return 0
    finally:
        if keep_temp:
            print("%s: 一時ファイルを %s に保持しました" % (PROG, tmp), file=sys.stderr)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
