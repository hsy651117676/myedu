# main/views/tools/ai_kb.py

# ================= 强制离线配置 =================
import os

os.environ["HF_HUB_OFFLINE"] = "1"

import chromadb
import requests
import logging
import jieba
import torch  # noqa: F401
import json
import time
import re
from chromadb.utils import embedding_functions
from django.conf import settings

from .archive_rules import ARCHIVE_RULES, MATERIAL_TO_CATEGORY

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
CHROMA_PATH = os.path.join(BASE_DIR, "chroma_db")

# ================= 常量表 =================
# 只要问句含这些字，且含字典中的材料名，就走字典直出
CLASSIFY_INTENT_WORDS = ["哪", "几", "归", "放", "属于"]

NUM_TO_CN = {
    "1": "一",
    "2": "二",
    "3": "三",
    "4": "四",
    "5": "五",
    "6": "六",
    "7": "七",
    "8": "八",
    "9": "九",
    "0": "零",
}

BGE_STRONG_DIST = 0.5
BGE_WEAK_DIST = 0.8

# 身份兜底
IDENTITY_TRIGGERS = [
    "你是谁",
    "你叫什么",
    "谁研发的",
    "谁开发的",
    "什么模型",
    "谁训练的",
]

# 字典直出的统一依据后缀
SOURCE_TAG = "\n\n> 📖 依据：档案十大类整理清单"

_ef = None
_collection = None
_all_docs = []


def _get_collection():
    global _ef, _collection, _all_docs
    if _collection is not None:
        return _collection
    try:
        logger.info("⏳ 正在初始化 BGE 向量模型 (设备: CPU)...")
        _ef = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="BAAI/bge-large-zh-v1.5", device="cpu"
        )
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        _collection = client.get_or_create_collection(
            name="archive_manual", embedding_function=_ef
        )
        _all_docs = _collection.get()["documents"]
        logger.info(f"✅ AI 知识库加载成功，共 {len(_all_docs)} 个片段。")
    except Exception as e:
        logger.error(f"❌ 向量库初始化失败: {e}")
    return _collection


def ask_archive_ai_stream(question):
    if not question:
        yield "请输入问题。"
        return

    # ================= 0. 身份兜底 =================
    if any(t in question for t in IDENTITY_TRIGGERS):
        yield (
            "我是黄胜原研发的专属档案 AI，服务于盘州市教育局档案室，"
            "7x24 小时为您解答档案专审、扫描、归档等问题。"
        )
        return

    # ================= 1. 材料归类直出（材料 → 类别，确定性映射） =================
    # 问句含类别疑问字 + 含字典中的材料名，才直出；否则交给模型
    has_classify_intent = any(w in question for w in CLASSIFY_INTENT_WORDS)
    if has_classify_intent:
        sorted_materials = sorted(MATERIAL_TO_CATEGORY.keys(), key=len, reverse=True)
        for material in sorted_materials:
            if material in question:
                cat_name = MATERIAL_TO_CATEGORY[material]
                detail = ARCHIVE_RULES.get(cat_name, "")
                yield (
                    f"**{material}** 属于 **【{cat_name}】**。\n\n"
                    f"**该类材料主要包括：**\n{detail}" + SOURCE_TAG
                )
                return

    # ================= 2. 检索（类别展开、业务操作、闲聊等全走这里） =================
    context = ""
    try:
        collection = _get_collection()
        if collection:
            question_chinese = question
            for num, cn in NUM_TO_CN.items():
                question_chinese = question_chinese.replace(num, cn)

            results = collection.query(
                query_texts=[question, question_chinese], n_results=5
            )
            strong_bge, weak_bge = [], []
            if results.get("documents") and results.get("distances"):
                for docs, dists in zip(results["documents"], results["distances"]):
                    for doc, dist in zip(docs, dists):
                        if dist <= BGE_STRONG_DIST:
                            strong_bge.append(doc)
                        elif dist <= BGE_WEAK_DIST:
                            weak_bge.append(doc)

            words1 = list(jieba.cut(question))
            words2 = list(jieba.cut(question_chinese))
            stop_words = [
                "怎么",
                "如何",
                "什么",
                "请问",
                "这个",
                "那个",
                "哪些",
                "包括",
                "一下",
                "我想",
            ]
            keywords = [
                w for w in (words1 + words2) if len(w) >= 2 and w not in stop_words
            ]
            if not keywords:
                keywords = [question]

            keyword_docs = []
            for kw in keywords:
                try:
                    r = collection.get(where_document={"$contains": kw}, limit=5)
                    if r.get("documents"):
                        keyword_docs.extend(r["documents"])
                except Exception as e:
                    logger.warning(f"关键词 {kw} 检索失败: {e}")

            if strong_bge:
                candidates = strong_bge + (weak_bge if keyword_docs else [])
            elif keyword_docs:
                candidates = weak_bge + keyword_docs
            else:
                candidates = []

            seen = set()
            merged = []
            for d in candidates + keyword_docs:
                if d not in seen:
                    seen.add(d)
                    merged.append(d)
            documents = merged[:5]
            context = "\n\n".join(documents)
    except Exception as e:
        logger.error(f"检索向量库时出错: {e}")

    # ================= 3. 统一 Prompt（闲聊/业务交给模型判断） =================
    context_display = context if context else "（无相关手册片段）"
    prompt = f"""你是黄胜原研发的专属档案 AI，服务于盘州市教育局档案室。

请先判断用户的问题类型，再按对应方式回答：

【情况一：闲聊 / 通识问题】
如果用户的问题属于打招呼、问天气、问历史人物、问你是谁、开玩笑、问心情、问常识等，请：
1. 用亲切、幽默、知无不言的语气直接回答，不要提“未记录”“查不到”。
2. 如果问你是谁，骄傲地说你是黄胜原研发的专属档案 AI。
3. 在回答的最后一句，加一句抱怨或调侃，引导用户回去干活。要求：
   - 你是坐在机房里的档案 AI，有硬件、有电费、有内存、有被反复提问的疲惫、有对档案业务的熟悉。从这些里自由选一个角度抱怨，每次换新的说法，不要重复之前用过的比喻。
   - 业务元素从干部人事档案业务里自由选，比如某类材料、某项审核、某类归档、某份表、某个流程，不要总用同一个。
   - 语言像同事之间开玩笑，口语化、有画面感，一到两句，不展开。

【情况二：档案业务问题】
如果用户的问题属于材料归类、操作步骤、专项审核、扫描归档、借阅转递、目录管理、工资任免等档案业务，请以档案业务专家身份回答：
你熟悉《干部人事档案工作条例》和干部人事档案整理规范，掌握收集、整理、保管、利用、审核、转递六大业务环节，熟悉十大类材料分类（含 4-1~4-4、9-1~9-4 子类）及“三龄两历一身份”专项审核要求。
1. **手册里有 → 肯定性回答**：如果【参考手册】明确提到了用户问的材料、业务、操作步骤，直接提取并分条列出，语气确定。回答末尾加：`> 📖 依据：档案整理规范`。
2. **手册里没有 → 以专家身份依据国家规范判断，并注明不确定**：如果【参考手册】没有直接提到，请依据《干部人事档案工作条例》和整理规范判断其归属或处理方式，格式为：“根据干部人事档案整理规范，【材料名】一般归入【X类】。此结论未经手册收录，请与章玲玲老师或李家贤老师确认。”
3. 涉及本平台具体操作（按钮位置、打印路径、扫描流程），以【参考手册】为准。
4. 不要编造手册中没有的具体操作路径。

【参考手册】
{context_display}

【用户问题】
{question}
"""

    # ================= 4. 请求 P40 接口 (真·流式) =================
    try:
        headers = {}
        api_key = settings.ARCHIVE_AI.get("API_KEY", "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        res = requests.post(
            settings.ARCHIVE_AI["BASE_URL"],
            json={
                "model": settings.ARCHIVE_AI["MODEL_NAME"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": settings.ARCHIVE_AI["TEMPERATURE"],
                "reasoning_budget_tokens": settings.ARCHIVE_AI[
                    "REASONING_BUDGET_TOKENS"
                ],
                "stream": True,  # 👈 告诉 P40，用流式返回
            },
            headers=headers,
            stream=True,  # 👈 告诉 requests，不要等下载完，边下边处理
            timeout=settings.ARCHIVE_AI["TIMEOUT"],
        )
        if res.status_code != 200:
            yield "P40 大模型接口未响应，请检查服务器状态。"
            return

        # ✅ 解析 SSE (Server-Sent Events) 流
        for line in res.iter_lines():
            if line:
                line_str = line.decode("utf-8")
                if line_str.startswith("data: "):
                    data_str = line_str[6:]
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk_data = json.loads(data_str)
                        delta = chunk_data["choices"][0].get("delta", {})
                        content = delta.get("content", "")
                        if content:
                            yield content  # 👈 拿到一个字立刻吐给前端，彻底解决首字等待
                    except json.JSONDecodeError:
                        continue

    except requests.exceptions.Timeout:
        yield "AI 思考时间超长，请稍后再试或联系管理员。"
    except Exception as e:
        logger.error(f"AI 请求失败: {e}")
        yield "AI 服务繁忙，请稍后再试。"
