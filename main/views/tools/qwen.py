from django.http import HttpResponse


def qwen_page(request):
    html = """
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="UTF-8">
        <title>本地大模型 - Qwen3.8</title>
        <style>
            html, body { margin: 0; padding: 0; height: 100%; overflow: hidden; transition: padding-top 0.3s; }
            iframe { width: 100%; height: 100%; border: none; display: block; }
            
            /* 悬浮提示条样式 */
            .warning-banner {
                position: fixed;
                top: 0;
                left: 0;
                width: 100%;
                background-color: #fdf6ec;
                color: #e6a23c;
                text-align: center;
                padding: 6px 30px 6px 0; /* 右侧留出关闭按钮的空间 */
                font-size: 13px;
                font-weight: bold;
                z-index: 9999;
                box-shadow: 0 1px 3px rgba(0,0,0,0.1);
                font-family: "Microsoft YaHei", sans-serif;
                line-height: 1.5;
                box-sizing: border-box;
                transition: opacity 0.3s ease;
            }
            .warning-main { color: #f56c6c; }
            .warning-sub { font-size: 12px; color: #909399; font-weight: normal; }

            /* 关闭按钮样式 */
            .close-btn {
                position: absolute;
                right: 15px;
                top: 50%;
                transform: translateY(-50%);
                cursor: pointer;
                font-size: 20px;
                font-weight: normal;
                color: #909399;
                line-height: 1;
            }
            .close-btn:hover { color: #f56c6c; }
            
            /* 隐藏时改变页面布局 */
            body.banner-closed { padding-top: 0 !important; }
            body.banner-closed .warning-banner { display: none; }

            /* iframe 加载失败提示 */
            .iframe-hint {
                position: fixed;
                bottom: 12px;
                left: 50%;
                transform: translateX(-50%);
                background: rgba(0,0,0,0.6);
                color: #fff;
                padding: 8px 16px;
                border-radius: 6px;
                font-size: 12px;
                font-family: "Microsoft YaHei", sans-serif;
                z-index: 9998;
                display: none;
            }
        </style>
    </head>
    <body style="padding-top: 50px;"> <!-- 初始给提示条留出高度 -->
        
        <div class="warning-banner" id="warningBanner">
            <span class="close-btn" onclick="closeBanner()" title="关闭提示">&times;</span>
            <div class="warning-main">⚠️ 提示：本地大模型现可正常使用。请勿随意调整参数，仅系统管理员有权配置。</div>
            <div class="warning-sub">（不使用中文的目的也是怕你们拿着乱配，把我AI弄傻了，要聊天就点上方“Chat”标签，别乱动其他的,chat里的参数随便你们调整了玩，只是调整不当跟你本次会话他会傻，不影响全局！）</div>
        </div>
        
        <!-- iframe 内嵌对话界面，路径 /llm/ 由 Nginx 代理（同源，避免 X-Frame-Options 拦截） -->
        <iframe id="llmFrame" src="/llm/" style="height: 100%;" allow="clipboard-read; clipboard-write; microphone"></iframe>
        <div class="iframe-hint" id="iframeHint">界面加载失败，请检查 /llm/ 服务是否正常</div>

        <script>
            // 检查用户是否曾经关闭过
            document.addEventListener('DOMContentLoaded', function() {
                if (localStorage.getItem('qwen_banner_closed') === 'true') {
                    document.body.classList.add('banner-closed');
                    document.body.style.paddingTop = '0px';
                }
            });

            // 关闭按钮逻辑
            function closeBanner() {
                var body = document.body;
                var banner = document.getElementById('warningBanner');
                
                // 动画平滑高度（这里用 CSS 过渡，直接隐藏）
                banner.style.opacity = '0';
                setTimeout(function() {
                    body.classList.add('banner-closed');
                    body.style.paddingTop = '0px';
                    // 记住用户的选择
                    localStorage.setItem('qwen_banner_closed', 'true');
                }, 300);
            }

            // iframe 加载失败提示
            var frame = document.getElementById('llmFrame');
            var hint = document.getElementById('iframeHint');
            var loaded = false;
            frame.addEventListener('load', function () { loaded = true; });
            setTimeout(function () {
                if (!loaded) { hint.style.display = 'block'; }
            }, 8000);
        </script>
    </body>
    </html>
    """
    return HttpResponse(html)
