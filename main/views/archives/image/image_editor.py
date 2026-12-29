"""
本地图片自动修图
this:myedu/main/views/archives/image/image_editor.py
html:myedu/templates/archives/image/image_editor.html
mssql:-
route:main/views/archives/image/urls.py
permission:login_required
note:纯展示页，不查库、不传 context；共享路径由前端按 UA 计算（Windows 走 UNC，Mac/Linux 走 SMB），
     路由：/archives/image/editor/ ，name=archive_image:image-editor
     scan_tree_page 只负责把「扫描作业材料树」这个内嵌页面吐出去（tree iframe 用），
     口径对齐 C# 客户端 ScanTool/UI/MaterialTreeManager.cs
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required


@login_required
def page(request):
    return render(request, "archives/image/image_editor.html")


@login_required
def scan_tree_page(request):
    """扫描作业专用材料树（iframe 内嵌页）

    与 components/archive_tree_embed.html 的区别：那棵树是「档案目录」共用件，
    所有引用它的页面都受影响；这棵树只服务于扫描作业，按客户端 MaterialTreeManager
    的口径把「应扫页数 vs 实扫页数」直接标在材料行上。
    """
    return render(request, "archives/image/_scan_tree_embed.html")
