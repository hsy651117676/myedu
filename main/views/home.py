from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.core.cache import cache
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
        except:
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
            # 遍历生成器，推给前端
            for text in ask_archive_ai_stream(question):
                yield f"data: {json.dumps({'text': text}, ensure_ascii=False)}\n\n"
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
