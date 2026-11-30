from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from main.cache import redis_cache as cache
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
import json
import logging

# 引入流式生成器
from main.views.tools.ai_kb import ask_archive_ai_stream

logger = logging.getLogger(__name__)


@login_required
def home_view(request):
    user = request.user
    cache_key = f"user_real_name_{user.id}"
    real_name = cache.get(cache_key)
    if real_name is None:
        try:
            real_name = user.profile.real_name or user.username
        except Exception:
            real_name = user.username
        cache.set(cache_key, real_name, 3600)

    context = {
        "real_name": real_name,
        "username": user.username,
        "is_superuser": user.is_superuser,
        "last_login": user.last_login,
    }
    return render(request, "index.html", context)


def welcome(request):
    return render(request, "welcome.html")


# === AI 专属问答接口（流式版） ===
@login_required
@csrf_exempt
def ai_chat_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持 POST"})

    try:
        data = json.loads(request.body)
        question = data.get("question", "").strip()
        if not question:
            return JsonResponse({"code": 400, "msg": "问题不能为空"})

        def event_stream():
            # 心跳帧：防止反代 / 浏览器 30s 超时断流
            yield ": ping\n\n"
            try:
                for text in ask_archive_ai_stream(question):
                    # 把 chunk 里的换行转义，避免 SSE 多行 data 前端解析错
                    safe = text.replace("\r", "").replace("\n", "\\n")
                    yield f"data: {json.dumps({'text': safe}, ensure_ascii=False)}\n\n"
            except Exception as e:
                logger.exception("流式生成异常")
                err = str(e).replace("\r", "").replace("\n", "\\n")
                yield f"data: {json.dumps({'text': f'服务异常: {err}'}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        response = StreamingHttpResponse(
            event_stream(), content_type="text/event-stream"
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response
    except Exception as e:
        logger.exception("AI 聊天接口异常")
        return JsonResponse({"code": 500, "msg": str(e)})
