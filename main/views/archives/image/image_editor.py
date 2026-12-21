"""
本地图片自动修图
this:myedu/main/views/archives/image/image_editor.py
html:myedu/templates/archives/image/image_editor.html
mssql:-
route:main/views/archives/image/urls.py
permission:login_required
note:纯展示页，不查库、不传 context；共享路径由前端按 UA 计算（Windows 走 UNC，Mac/Linux 走 SMB），
     路由：/archives/image/editor/ ，name=archive_image:image-editor
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required


@login_required
def page(request):
    return render(request, "archives/image/image_editor.html")
