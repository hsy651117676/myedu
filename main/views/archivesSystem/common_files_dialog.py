"""
this:myedu/main/views/archivesSystem/common_files_dialog.py
html:myedu/templates/archivesSystem/common_files_add_dialog.html
html:myedu/templates/archivesSystem/common_files_edit_dialog.html
功能：常用文件 - 新增 / 编辑人员弹窗的页面渲染视图。
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required


@login_required
def add_dialog(request):
    return render(request, "archivesSystem/common_files_add_dialog.html")


@login_required
def edit_dialog(request):
    return render(request, "archivesSystem/common_files_edit_dialog.html")
