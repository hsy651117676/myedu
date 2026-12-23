"""
this: main/views/tools/html5piano.py
html: static/HTML5piano.html
mssql: （无，不直连库）
route: tools/piano/
permission: （无）
note: 键盘电子琴直接把静态页吐出来，不做任何处理。
      原来的 linux / encrypt / decrypt 三个函数指向 placeholder.html，
      现已各自落地：linux 走 linux_cmd，加解密走 crypto_kit。
      因此本文件只剩 piano，templates/placeholder.html 也不再被任何代码引用。
"""

import os

from django.conf import settings
from django.http import HttpResponse


def piano(request):
    path = os.path.join(settings.BASE_DIR, "static", "HTML5piano.html")
    with open(path, "r", encoding="utf-8") as f:
        return HttpResponse(f.read())
