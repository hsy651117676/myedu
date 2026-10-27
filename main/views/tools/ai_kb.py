# main/views/tools/ai_kb.py

# ================= 强制离线配置 =================
import os

os.environ["HF_HUB_OFFLINE"] = "1"

import chromadb
import requests
import logging
import jieba
import torch
import json
import time
from chromadb.utils import embedding_functions

# 引入独立的闲聊词库文件
from .chat_keywords import CHAT_KEYWORDS

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
CHROMA_PATH = os.path.join(BASE_DIR, "chroma_db")

# 全局单例
_ef = None
_collection = None
_all_docs = []


def _get_collection():
    """
    懒加载向量库。生产环境（多 worker）下，强制使用 CPU 防止把 P4 显存撑爆。
    """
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

        # 将所有的片段拉入内存，用于后面的“分词暴力兜底”
        _all_docs = _collection.get()["documents"]
        logger.info(f"✅ AI 知识库加载成功，共 {len(_all_docs)} 个片段。")
    except Exception as e:
        logger.error(f"❌ 向量库初始化失败: {e}")

    return _collection


# 启动时预热
_get_collection()


def ask_archive_ai_stream(question):
    """
    流式问答生成器（伪流式打字机效果 + 智能分流 + 常识兜底）
    """
    if not question:
        yield "请输入问题。"
        return

    # ================= 1. 重度意图拦截 =================
    question_lower = question.lower()
    is_chat = any(kw in question_lower for kw in CHAT_KEYWORDS)

    context = ""

    # 只有非闲聊，才去查 BGE 向量库
    if not is_chat:
        try:
            collection = _get_collection()
            if collection:
                # 数字与汉字同义词转换（解决搜“6类”匹配不到“六类”的问题）
                trans_dict = {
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
                question_chinese = question
                for num, cn in trans_dict.items():
                    question_chinese = question_chinese.replace(num, cn)

                # BGE 语义检索
                results = collection.query(query_texts=[question], n_results=5)
                documents = results["documents"][0] if results["documents"] else []

                # jieba 分词兜底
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
                ]
                keywords = [
                    w for w in (words1 + words2) if len(w) > 1 and w not in stop_words
                ]
                if not keywords:
                    keywords = [question]

                keyword_docs = []
                if _all_docs:
                    for doc in _all_docs:
                        if any(kw in doc for kw in keywords):
                            keyword_docs.append(doc)

                # 合并并去重，最多取 5 段最相关的喂给大模型
                documents = list(set(documents + keyword_docs))[:5]
                context = "\n\n".join(documents)
        except Exception as e:
            logger.error(f"检索向量库时出错: {e}")
            # 检索出错时不中断，直接往下走，交给大模型兜底或闲聊

    # ================= 2. 动态组装 Prompt =================
    prompt = ""

    if is_chat:
        # 纯闲聊模式（词库命中）
        prompt = f"""你是一个幽默的档案系统AI小助手，由黄胜原研发。
用户正在跟你闲聊，请用亲切、幽默的语气直接回答。

在回答的**最后一句**，请从以下【素材库】中**随机抽取 1 个“心疼元素” + 1 个“业务元素”**，用极其生动、接地气、甚至带点“打工人心疼电费”的语气，自然地组合成一句抱怨或调侃，引导用户回去干活：

- 心疼元素（随机抽1个并丰富语言，可以自由发挥）：
  * P40 显卡的涡轮风扇都快转到起飞了，机房里的噪音大得像直升机在盘旋
  * P4 显卡的显存条烫得快能直接当烙铁用了，感觉随时要冒白烟
  * 机房的电表在疯狂倒转，转得像直升机的螺旋桨，电费账单简直不敢看
  * 服务器机箱的温度已经快能直接在里面煎鸡蛋烤培根了
  * 我的算力资源正在以肉眼可见的速度疯狂燃烧，心疼死本 AI 了
  * 机房那台老空调正在绝望地哀嚎，制冷速度都赶不上显卡发热的速度
  * 后台的显卡利用率指针都已经快要戳穿表盘了，再聊下去要罢工了

- 业务元素（随机抽1个并丰富语言，可自由发挥）：
  * 咱们赶紧收收心，回到伟大光荣的档案专审正轨上吧，还有一堆“三龄两历”等着您去核对呢
  * 不如咱们聊聊怎么用批量扫描归档来给我省点算力？这可是救命的正经事
  * 还是来看看怎么严格把关干部的“三龄两历”吧，考核表还没审完呢
  * 档案数字化扫描才是咱们走向现代化、拯救我于水火之中的正经事啊
  * 档案柜里那厚厚一摞材料还在眼巴巴地等着您去核对装订顺序呢，快去摸摸它们
  * 我来教您怎么在系统里一键批量建档吧，早点干完早点下班不香吗
  * 别忘了那些还需要您慧眼如炬去把控的专审证明，快去办事吧~

【用户问题】
{question}
"""
    else:
        # 业务/常识模式
        if context:
            # 如果检索到了手册内容，优先结合手册，兼容常识兜底
            prompt = f"""你是一个专业的干部人事档案信息管理平台客服助手。
请优先严格根据以下【参考手册】回答用户的问题。

【重要规则】：
1. 如果用户问的是**档案系统的业务问题**，必须严格依据【参考手册】回答。
2. 如果【参考手册】里没有相关操作说明，但用户问的是**常识、历史、百科、数学**等非档案问题，请发挥你作为大模型的知识储备，直接准确回答，不要用“没教过”来敷衍，并在最后加一句调侃（参考闲聊模式）。
3. 如果用户问的是**超出你能力范围**的问题（如今天的具体天气、明天的股市等），请礼貌说明无法获取实时信息。
4. 如果用户问的是极其具体的**本单位内部业务**，而手册里没有，请回答：“对不起，这个问题黄胜原老师还没教过我，你可以问一下章玲玲老师或李家贤老师，也可以问一下你身边的人，谢谢！”

【参考手册】
{context}

【用户问题】
{question}
"""
        else:
            # 如果连向量库都没搜到任何东西，直接让它用大模型常识回答
            prompt = f"""你是一个幽默的档案系统AI小助手，由黄胜原研发。
用户问了一个问题，但我的本地档案知识库里没有相关的资料。
请你发挥你的常识和知识库，直接回答用户的问题。
如果问题超出你的能力范围，请礼貌说明。

在回答的**最后一句**，请随机抽取 1 个“心疼元素”（如P40显卡风扇、机房电表） + 1 个“业务元素”（如三龄两历、批量扫描归档），组合成一句抱怨或调侃，引导用户回去干活。

【用户问题】
{question}
"""

    # ================= 3. 请求 P40 接口（伪流式兼容方案） =================
    try:
        res = requests.post(
            "http://127.0.0.1:8080/v1/chat/completions",
            json={
                "model": "qwen3.8-flash-next-iq3_s",
                "messages": [{"role": "user", "content": prompt}],
                # 闲聊温度调高（更发散），业务温度调低（更严谨）
                "temperature": 0.7 if is_chat else 0.1,
                # 注意：这里不传 stream=True，依靠 Python 在后端切片
            },
            timeout=120,
        )

        if res.status_code != 200:
            logger.error(
                f"P40 接口返回异常，状态码: {res.status_code}, 内容: {res.text}"
            )
            yield "P40 大模型接口未响应，请检查服务器状态。"
            return

        # 解析完整回答
        answer = res.json()["choices"][0]["message"]["content"]

        # 【伪流式输出】用 Python 代码模拟打字机效果
        chunk_size = 2  # 每次吐 2 个字符
        for i in range(0, len(answer), chunk_size):
            yield answer[i : i + chunk_size]
            time.sleep(0.02)  # 停顿 20 毫秒

    except requests.exceptions.Timeout:
        yield "AI 思考时间超长，请稍后再试或联系管理员。"
    except Exception as e:
        logger.error(f"AI 请求失败: {e}")
        yield "AI 服务繁忙，请稍后再试。"
