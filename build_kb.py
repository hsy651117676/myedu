# myedu/build_kb.py

import os

# ================= 环境配置 =================
# 构建脚本与线上检索保持完全一致：强制 CPU。
# 原因：GPU(float16) 与 CPU(float32) 的 embedding 可能有微小数值漂移，
# 虽然不影响排序，但"构建用 GPU、检索用 CPU"会让人怀疑检索结果，
# 构建是一次性任务，慢一点可接受，统一 CPU 最稳。
os.environ["CUDA_VISIBLE_DEVICES"] = ""  # 屏蔽所有 GPU，强制 CPU
os.environ["HF_HUB_OFFLINE"] = "1"  # 离线模式（模型需已缓存）
# os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"  # 仅首次联网下载模型时临时取消注释

import re
import hashlib
import chromadb
from chromadb.utils import embedding_functions

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHROMA_PATH = os.path.join(BASE_DIR, "chroma_db")
TXT_PATH = os.path.join(BASE_DIR, "manual.txt")

COLLECTION_NAME = "archive_manual"
TEMP_COLLECTION_NAME = "archive_manual_new"
MAX_CHUNK = 600  # 单块最大字数
MIN_CHUNK = 10  # 短于此值合并到上一块（不丢弃）
BATCH_SIZE = 32  # P4/CPU 下 32 较稳；OOM 会自动减半

# ================= 切分 =================
# 切分边界（按优先级）：
#   1. H1/H2/H3 标题            -> #{1,3}\s
#   2. [操作] 块                -> \[操作\]
#   3. Q：/Q: 问答块            -> Q[：:]
#   4. 类号列表项（1~10、4-1、9-2-1） -> \s*-\s+\d+(-\d+)*\s
SPLIT_PATTERN = re.compile(
    r"\n(?="
    r"#{1,3}\s"
    r"|\[操作\]"
    r"|Q[：:]"
    r"|\s*-\s+\d+(-\d+)*\s"
    r")",
    re.MULTILINE,
)

# 纯标题行（单行，以 # 开头，无正文）
_HEADING_ONLY = re.compile(r"#{1,3}\s[^\n]+")


def _split_long(text: str, max_len: int = MAX_CHUNK) -> list[str]:
    """
    对超长文本按句子边界二次切分，保证不切断句子。
    先按换行分段；单段仍超长，再按 。；？！ 切。
    """
    paragraphs = [p for p in text.split("\n") if p.strip()]
    chunks, current = [], ""
    for p in paragraphs:
        if len(p) > max_len:
            # 单段就超长：先 flush 当前，再按句号/分号/问号/感叹号切
            if current.strip():
                chunks.append(current.strip())
                current = ""
            sentences = re.split(r"(?<=[。；？！])", p)
            for s in sentences:
                if not s.strip():
                    continue
                if len(current) + len(s) <= max_len:
                    current += s
                else:
                    if current.strip():
                        chunks.append(current.strip())
                    current = s
        else:
            if len(current) + len(p) + 1 <= max_len:
                current += p + "\n"
            else:
                if current.strip():
                    chunks.append(current.strip())
                current = p + "\n"
    if current.strip():
        chunks.append(current.strip())
    return chunks


def smart_split(text: str) -> list[str]:
    """按语义边界切分手册，返回知识片段列表。

    标题与正文合并：避免标题单独成片（孤儿片），导致检索时
    AI 只看到标题、看不到具体答案。
    """
    # 1. 文件首行若是 # 标题，先单独打点（正则只匹配 \n 后，首行会漏切）
    text = re.sub(r"^(#{1,3}\s)", r"@@SPLIT@@\n\n\1", text, count=1)

    # 2. 在语义边界前插入断点
    text = SPLIT_PATTERN.sub("\n\n@@SPLIT@@\n\n", text)

    # 3. 按断点切
    raw_chunks = text.split("@@SPLIT@@")

    final_chunks = []
    pending_title = ""  # 暂存"纯标题"，等下一个非标题块合并

    for chunk in raw_chunks:
        chunk = chunk.strip()
        if not chunk:
            continue

        # 4. 纯标题：暂存，等正文合并（不单独成片）
        if _HEADING_ONLY.fullmatch(chunk):
            if pending_title:
                # 连续标题（如 ## 系统管理 紧跟 ### 档案用户管理），先拼起来
                pending_title += "\n" + chunk
            else:
                pending_title = chunk
            continue

        # 5. 非标题：与 pending_title 合并
        if pending_title:
            combined = pending_title + "\n\n" + chunk
            pending_title = ""
            if len(combined) > MAX_CHUNK:
                final_chunks.extend(_split_long(combined, MAX_CHUNK))
            else:
                final_chunks.append(combined)
        else:
            if len(chunk) > MAX_CHUNK:
                final_chunks.extend(_split_long(chunk, MAX_CHUNK))
            else:
                final_chunks.append(chunk)

    # 6. 收尾：如果文件末尾是孤立的标题（无正文），单独成片
    if pending_title:
        final_chunks.append(pending_title)

    # 7. 短块合并到上一块（MIN_CHUNK 兜底，避免极短碎片）
    merged = []
    for c in final_chunks:
        if len(c) < MIN_CHUNK and merged:
            merged[-1] += "\n" + c
        else:
            merged.append(c)

    return merged


# ================= 去重 =================
def dedupe_chunks(chunks: list[str]) -> list[str]:
    """按内容去重，保持原顺序。"""
    seen = set()
    unique = []
    for c in chunks:
        if c not in seen:
            seen.add(c)
            unique.append(c)
    return unique


# ================= 入库 =================
def _add_with_retry(collection, documents, ids, batch_size=BATCH_SIZE):
    """分批入库，OOM 自动减半重试。"""
    total = len(documents)
    i = 0
    while i < total:
        end = min(i + batch_size, total)
        batch_docs = documents[i:end]
        batch_ids = ids[i:end]
        try:
            collection.add(documents=batch_docs, ids=batch_ids)
            print(f"⏳ 已入库: {end} / {total} 条（batch={batch_size}）")
            i = end
        except RuntimeError as e:
            if "out of memory" in str(e).lower() or "cuda" in str(e).lower():
                new_size = max(1, batch_size // 2)
                if new_size == batch_size:
                    raise
                print(f"⚠️ 疑似 OOM，batch 从 {batch_size} 降到 {new_size} 重试…")
                batch_size = new_size
            else:
                raise
    return batch_size


def build_knowledge_base():
    print("🚀 开始构建 AI 档案知识库…")

    if not os.path.exists(TXT_PATH):
        print(f"❌ 找不到知识文件: {TXT_PATH}")
        return

    with open(TXT_PATH, "r", encoding="utf-8") as f:
        text = f.read()

    # 1. 切分
    chunks = smart_split(text)
    print(f"✅ 文本切分完成，共 {len(chunks)} 个知识片段。")

    # 2. 去重
    before = len(chunks)
    chunks = dedupe_chunks(chunks)
    if len(chunks) < before:
        print(
            f"🧹 去重：{before} -> {len(chunks)} 条（去掉 {before - len(chunks)} 条重复）"
        )

    if not chunks:
        print("❌ 切分结果为空，终止构建。")
        return

    # 3. 切分效果预览（重点看长段落有没有被切断）
    print("\n" + "=" * 50)
    print("🔍 切分效果预览（前 5 条）：")
    for i, c in enumerate(chunks[:5]):
        print(f"\n【片段 {i + 1}】长度: {len(c)} 字")
        print(f"内容开头: {c[:100].replace(chr(10), ' ')}…")
    print("=" * 50 + "\n")

    # 4. 加载模型（强制 CPU，与线上一致）
    print("⏳ 正在加载 BAAI/bge-large-zh-v1.5 模型 (设备: CPU)…")
    try:
        ef = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="BAAI/bge-large-zh-v1.5", device="cpu"
        )
    except Exception as e:
        print(f"❌ 模型加载失败: {e}")
        print(
            "   请先联网下载模型（临时注释 HF_HUB_OFFLINE），"
            "或确认 ~/.cache/huggingface 已缓存。"
        )
        return

    # 5. 初始化客户端，先写入临时集合（非原子操作的兜底）
    client = chromadb.PersistentClient(path=CHROMA_PATH)

    # 清理可能残留的临时集合
    try:
        client.delete_collection(name=TEMP_COLLECTION_NAME)
        print("🗑️ 已清理残留临时集合")
    except Exception:
        pass

    temp = client.create_collection(name=TEMP_COLLECTION_NAME, embedding_function=ef)

    # 6. 入库（id 带内容哈希，便于追踪与去重）
    ids = [f"chunk_{hashlib.md5(c.encode('utf-8')).hexdigest()[:12]}" for c in chunks]
    try:
        final_batch = _add_with_retry(temp, chunks, ids)
        print(f"✅ 临时集合写入完成（最终 batch={final_batch}）")
    except Exception as e:
        print(f"❌ 入库失败: {e}")
        print("⚠️ 旧库未被删除，线上服务不受影响。")
        return

    # 7. 校验
    actual = temp.count()
    if actual != len(chunks):
        print(f"❌ 入库数量不一致：期望 {len(chunks)}，实际 {actual}")
        print("⚠️ 旧库未被删除，线上服务不受影响。")
        return
    print(f"✅ 校验通过：{actual} 条全部入库")

    # 8. 原子替换：删旧 → 用临时集合数据建新 → 删临时
    #    ChromaDB 没有 rename，只能"读临时 -> 写正式"。数据量不大时很快。
    print("🔁 正在替换正式集合…")
    try:
        # 8.1 读临时集合全部数据
        data = temp.get()
        docs = data["documents"]
        temp_ids = data["ids"]
        embeddings = data.get("embeddings")  # 可能为 None

        # 8.2 删旧集合前最后确认一次，避免误删
        if temp.count() != len(chunks):
            print("❌ 临时集合数量异常，放弃替换，旧库保留。")
            return

        try:
            client.delete_collection(name=COLLECTION_NAME)
            print("🗑️ 已删除旧集合")
        except Exception:
            pass
        final = client.create_collection(name=COLLECTION_NAME, embedding_function=ef)

        # 8.3 回填（带 embeddings 直接写，避免重算）
        if embeddings is not None:
            final.add(documents=docs, ids=temp_ids, embeddings=embeddings)
        else:
            # 极端情况：get() 没返回 embeddings，退化为重新计算
            final.add(documents=docs, ids=temp_ids)

        # 8.4 校验正式集合
        if final.count() != len(chunks):
            print(f"❌ 正式集合数量异常：{final.count()}，期望 {len(chunks)}")
            return

        # 8.5 删临时集合
        client.delete_collection(name=TEMP_COLLECTION_NAME)
        print("🗑️ 已清理临时集合")
    except Exception as e:
        print(f"❌ 替换正式集合失败: {e}")
        print("⚠️ 临时集合保留，可手动排查；旧集合可能已被删除，请检查。")
        return

    print("🎉 知识库构建完成！现在你可以去页面问 AI 助手了。")
    print(
        "ℹ️ 提示：ai_kb.py 的 _all_docs 是启动时加载的，重启 Django 进程后新库才会生效。"
    )


if __name__ == "__main__":
    build_knowledge_base()
