# myedu/storage.py
from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class LooseManifestStaticFilesStorage(ManifestStaticFilesStorage):
    """跳过 source map 引用的严格检查（.map 缺失时返回原文件名）"""

    def hashed_name(self, name, content=None, filename=None):
        try:
            return super().hashed_name(name, content, filename)
        except ValueError:
            # .map 文件缺失，返回原文件名（不 hash）
            if name.endswith(".map"):
                return name
            raise
