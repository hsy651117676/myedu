# myedu/build_kb.py

# ============================================================================
# 1. 环境与显卡绑定（必须在 import torch 之前）
# ============================================================================
import os

# 强行把当前脚本的 CUDA 映射到 P4（对应 nvidia-smi 里的卡 1），避开被占满的 P40
os.environ["CUDA_VISIBLE_DEVICES"] = "1"
# 设置 HuggingFace 国内镜像，防止下载 1.2GB 的 BGE 模型时卡死断网
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

import re
import torch
import chromadb
from chromadb.utils import embedding_functions

# ============================================================================
# 2. 核心配置
# ============================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHROMA_PATH = os.path.join(BASE_DIR, "chroma_db")
TXT_PATH = os.path.join(BASE_DIR, "manual.txt")


def build_knowledge_base():
    print("🚀 开始构建 AI 档案知识库...")

    if not os.path.exists(TXT_PATH):
        print(f"❌ 找不到知识文件: {TXT_PATH}，请确认 manual.txt 放在项目根目录！")
        return

    # 读取文本
    with open(TXT_PATH, "r", encoding="utf-8") as f:
        text = f.read()

    # 智能切分：按 Markdown 标题（#、##、###）切分
    sections = re.split(r"\n(?=#|##|###)", text)

    chunks = []
    for sec in sections:
        sec = sec.strip()
        if len(sec) > 10:
            # 如果单个段落太长（超过500字），进行二次切分
            if len(sec) > 500:
                sub_paragraphs = sec.split("\n\n")
                current = ""
                for p in sub_paragraphs:
                    if len(current) + len(p) < 500:
                        current += p + "\n"
                    else:
                        if current.strip():
                            chunks.append(current.strip())
                        current = p + "\n"
                if current.strip():
                    chunks.append(current.strip())
            else:
                chunks.append(sec)

    print(f"✅ 文本切分完成，共切分为 {len(chunks)} 个知识片段。")

    # 配置 BGE 中文向量模型（因为前面设置了 CUDA_VISIBLE_DEVICES="1"，这里的 cuda 就是 P4）
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"⏳ 正在加载 BAAI/bge-large-zh-v1.5 模型 (设备: {device.upper()})...")

    ef = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name="BAAI/bge-large-zh-v1.5", device=device
    )

    # 初始化向量库
    client = chromadb.PersistentClient(path=CHROMA_PATH)

    # 如果之前建过旧库，先删掉，防止新旧向量维度冲突
    try:
        client.delete_collection(name="archive_manual")
        print("🗑️ 已清理旧的向量库")
    except Exception:
        pass

    collection = client.create_collection(name="archive_manual", embedding_function=ef)

    # 分批写入向量库
    batch_size = 50
    total = len(chunks)
    for i in range(0, total, batch_size):
        batch = chunks[i : i + batch_size]
        collection.add(
            documents=batch, ids=[f"chunk_{i + j}" for j in range(len(batch))]
        )
        print(f"⏳ 已入库: {min(i + batch_size, total)} / {total} 条")

    print("🎉 知识库构建完成！现在你可以去页面问 AI 助手了。")


if __name__ == "__main__":
    build_knowledge_base()
