package com.mixfleet.probe.publish;

/**
 * Anti-corruption layer (ACL) for the Douyin creator web console.
 *
 * Every Douyin-specific detail lives here: URLs, DOM selectors, injected JS
 * snippets, page-state classification and failure text. The adapter
 * ({@link DouyinWebPublishAdapter}) and the shared core only see the
 * platform-neutral adapter port; when Douyin changes its page, this file is
 * the only place that needs updating.
 */
public final class DouyinWebAcl {
    private DouyinWebAcl() {}

    public static final String PLATFORM = "douyin";
    public static final String HOME_URL = "https://creator.douyin.com/";
    public static final String UPLOAD_URL = "https://creator.douyin.com/creator-micro/content/upload";
    public static final String LOGGED_IN_URL_FRAGMENT = "creator.douyin.com/creator-micro";
    public static final String UPLOAD_SUBMITTED_URL_FRAGMENT = "/creator-micro/content/manage";
    public static final String COOKIE_URL = "https://creator.douyin.com";

    // Failure outputs are classified by the shared core's publish_failure_hint
    // (login words → 登录失效; timeout words → 结果未知; video words → 视频问题).
    // Pre-submit failures deliberately avoid timeout words so they never become
    // outcome_unknown; only a post-submit confirmation timeout does.
    public static final String OUT_LOGIN_EXPIRED = "login_expired: 登录已失效或未登录，请重新登录。";
    public static final String OUT_PAGE_LOAD_FAILED = "page_load_failed: 上传页加载过慢，未进入发布页，请重试。";
    public static final String OUT_VIDEO_MISSING = "video_missing: 找不到成片文件，无法上传。";
    public static final String OUT_NO_UPLOAD_ENTRY = "page_changed: 未找到上传入口（页面可能已改版）。";
    public static final String OUT_FILE_CHOOSER_NOT_OPENED = "file_chooser_not_opened: WebView 未触发文件选择回调（系统拦截或页面改版）。";
    public static final String OUT_PUBLISH_PAGE_NOT_REACHED = "page_changed: 选择成片后未进入发布页（页面可能已改版）。";
    public static final String OUT_TITLE_FILL_FAILED = "page_changed: 标题写入失败（页面可能已改版）。";
    public static final String OUT_UPLOAD_FAILED = "video upload failed: 视频上传失败，请检查成片后重试。";
    public static final String OUT_UPLOAD_INCOMPLETE = "upload_incomplete: 视频上传未完成，请稍后重试。";
    /** Chose a file, the page bounced back to the upload entry (video rejected before the edit page). */
    public static final String OUT_UPLOAD_REJECTED = "upload_rejected: 选择成片后页面回到上传页，平台未受理该视频（格式/大小不符或上传失败），请检查成片后重试。";
    public static final String OUT_PUBLISH_BTN_MISSING = "page_changed: 未找到发布按钮（页面可能已改版，需更新适配器）。";
    public static final String OUT_PUBLISH_BTN_DISABLED = "publish_button_disabled: 发布按钮暂不可用，请检查必填项后重试。";
    public static final String OUT_VERIFICATION_REQUIRED = "verification_required: 触发短信验证，请在手机上完成验证后重试。";
    public static final String OUT_PLATFORM_REJECTED = "platform_rejected: 平台提示发布失败或操作频繁，请到抖音创作者中心查看。";
    public static final String OUT_SUBMIT_TIMEOUT = "submit_timeout: 点击发布后 60s 未确认结果（timeout），请先到平台后台确认。";
    /** Pre-submit hard deadline hit: nothing was submitted, so wording avoids timeout/超时 (not outcome_unknown). */
    public static final String OUT_UNFINISHED = "publish_unfinished: 发布流程在截止前未完成（尚未提交发布），请重试。";
    public static final String OUT_SUCCESS = "submitted: WebView 创作者中心已跳转至作品管理页";

    /** Build a desktop Chrome UA that keeps the WebView's real engine version. */
    public static String desktopUserAgent(String webViewUa) {
        String version = "131.0.0.0";
        if (webViewUa != null) {
            java.util.regex.Matcher m = java.util.regex.Pattern.compile("Chrome/([0-9.]+)").matcher(webViewUa);
            if (m.find()) version = m.group(1);
        }
        return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/" + version + " Safari/537.36";
    }

    /** Force a desktop-width layout (1280 CSS px) regardless of device viewport. */
    public static final String JS_DESKTOP_VIEWPORT =
            "(function(){try{var m=document.querySelector('meta[name=viewport]');" +
            "if(m){m.content='width=1280';}else{m=document.createElement('meta');m.name='viewport';m.content='width=1280';document.head.appendChild(m);}" +
            "return 'ok';}catch(e){return 'err:'+e;}})()";

    /**
     * Issue #27: click one of the login page's built-in tabs (扫码登录 / 验证码登录 / 密码登录)
     * by visible text. Never injects credentials and never submits the form; returns
     * "clicked:<tag>" or "not_found".
     */
    public static String jsClickLoginTab(String label) {
        return "(function(){try{var want=" + jsString(label) + ";" +
                "var all=document.querySelectorAll('button,div,span,a,li,p');" +
                "var exact=null,loose=null;" +
                "for(var i=0;i<all.length;i++){var el=all[i];var t=String(el.innerText||'').trim();" +
                "if(!t)continue;var r=el.getBoundingClientRect();if(r.width<=0||r.height<=0)continue;" +
                "if(t===want){exact=el;if(el.children.length===0)break;}" +
                "else if(!loose&&t.indexOf(want)>=0&&t.length<=want.length+6){loose=el;}}" +
                "var target=exact||loose;if(!target)return 'not_found';" +
                "target.click();return 'clicked:'+String(target.tagName||'');" +
                "}catch(e){return 'err:'+e;}})()";
    }

    /**
     * Scroll/focus the first SMS/password input after switching away from QR. Also widens the
     * viewport from 1280 to 720 so the desktop login form is readable on a phone without
     * changing the upload page's desktop layout (this runs only on the login page).
     */
    public static final String JS_FOCUS_LOGIN_INPUT =
            "(function(){try{var sels=['input[placeholder*=\"手机号\"]','input[placeholder*=\"手机\"]'," +
            "'input[type=\"tel\"]','input[placeholder*=\"验证码\"]','input[placeholder*=\"密码\"]','input[type=\"password\"]'];" +
            "var el=null;for(var i=0;i<sels.length;i++){var e=document.querySelector(sels[i]);" +
            "if(e){var r=e.getBoundingClientRect();if(r.width>0&&r.height>0){el=e;break;}}}" +
            "try{var m=document.querySelector('meta[name=viewport]');if(m){m.content='width=720';}}catch(e){}" +
            "if(!el)return 'no_input';" +
            "try{el.scrollIntoView({block:'center',inline:'center'});}catch(e){}" +
            "try{el.focus();}catch(e){}" +
            "return 'ok:'+(el.getAttribute('placeholder')||el.type||'');" +
            "}catch(e){return 'err:'+e;}})()";

    /** QR selectors in priority order (verified 2026-12 on creator.douyin.com). */
    private static final String[] QR_SELECTORS = {
            "div#animate_qrcode_container img[src^=\"data:image\"]",
            "div#douyin_login_comp_scan_code_qrcode img[src^=\"data:image\"]",
            "div[class*=\"animate_qrcode_container\"] img[src^=\"data:image\"]",
            "div[class*=\"scan_qrcode_login_content\"] img[src^=\"data:image\"]",
            "img[aria-label=\"二维码\"]",
    };

    private static final String[] UPLOAD_INPUT_SELECTORS = {
            "input.upload-btn-input",
            "div[class^=\"container\"] input[accept]",
            "div[class*=\"container\"] input[accept]",
            "div[class^=\"container\"] input[type=\"file\"]",
            "input[type=\"file\"][accept*=\"video\"]",
    };

    private static String jsStringArray(String[] values) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < values.length; i++) {
            if (i > 0) sb.append(',');
            sb.append(jsString(values[i]));
        }
        return sb.append(']').toString();
    }

    /** JSON/JS string literal escaping. */
    public static String jsString(String value) {
        if (value == null) return "null";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '\\': sb.append("\\\\"); break;
                case '"': sb.append("\\\""); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                case '<': sb.append("\\u003c"); break;
                case '>': sb.append("\\u003e"); break;
                case '&': sb.append("\\u0026"); break;
                case '\u2028': sb.append("\\u2028"); break;
                case '\u2029': sb.append("\\u2029"); break;
                default:
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.append('"').toString();
    }

    /**
     * Page probe: returns a JSON string describing the current Douyin page.
     * Never returns huge data (QR image bytes are fetched separately via
     * {@link #JS_FETCH_QR}); strings are always plain strings, never null.
     */
    public static final String PROBE_JS = "(function(){try{" +
            "var qrSels=" + jsStringArray(QR_SELECTORS) + ";" +
            "var href=String(location.href||'');var title=String(document.title||'');" +
            "var body=(document.body&&document.body.innerText)||'';body=String(body);" +
            "var qrEl=null;for(var i=0;i<qrSels.length;i++){var el=document.querySelector(qrSels[i]);if(el&&el.getAttribute('src')){qrEl=el;break;}}" +
            "var qrSrc=qrEl?String(qrEl.getAttribute('src')||''):'';" +
            "var qrSig=qrSrc?(qrSrc.length+':'+qrSrc.slice(-24)):'';" +
            "var qrExpired=false;var nodes=document.querySelectorAll('div,span,p');" +
            "for(var j=0;j<nodes.length;j++){if((nodes[j].innerText||'').trim()==='二维码失效'){qrExpired=true;break;}}" +
            "function vis(sel){var e=document.querySelector(sel);if(!e)return false;var r=e.getBoundingClientRect();return r.width>0&&r.height>0;}" +
            "var titleInput=document.querySelector('input[placeholder*=\"填写作品标题\"]');" +
            "var hasTitleInput=!!(titleInput&&titleInput.getBoundingClientRect().width>0);" +
            "var titleValue=titleInput?String(titleInput.value||''):'';" +
            "var hasDesc=vis('div.zone-container[contenteditable=\"true\"]');" +
            "var buttons=[].slice.call(document.querySelectorAll('button')).filter(function(b){return b.getBoundingClientRect().width>0;});" +
            "var hasPublishBtn=buttons.some(function(b){return (b.innerText||'').trim()==='发布';});" +
            "var uploadSelectors=" + jsStringArray(UPLOAD_INPUT_SELECTORS) + ";" +
            "var hasUploadInput=false;for(var u=0;u<uploadSelectors.length;u++){if(document.querySelector(uploadSelectors[u])){hasUploadInput=true;break;}}" +
            "var sms=document.querySelector('input[placeholder*=\"验证码\"], input[placeholder*=\"短信\"], input[placeholder*=\"手机号\"]');" +
            "var smsVisible=!!(sms&&sms.getBoundingClientRect().width>0);" +
            "var qrContainer=!!document.querySelector('#animate_qrcode_container, div[class*=\"animate_qrcode_container\"]');" +
            "var scanLogin=body.indexOf('扫码登录')>=0;" +
            "var phoneLogin=body.indexOf('手机号登录')>=0||body.indexOf('验证码登录')>=0;" +
            "var ready=document.readyState==='complete'&&body.length>120;" +
            "var loggedIn=href.indexOf('creator.douyin.com/creator-micro')>=0&&ready&&!qrContainer&&!scanLogin&&!phoneLogin;" +
            "return JSON.stringify({" +
            "href:href,title:title,bodyLen:body.length," +
            "scanLogin:scanLogin,phoneLogin:phoneLogin,qrContainer:qrContainer," +
            "qrSig:qrSig,qrExpired:qrExpired,loggedIn:loggedIn," +
            "hasUploadInput:hasUploadInput,hasTitleInput:hasTitleInput,hasDesc:hasDesc,titleValue:titleValue," +
            "hasPublishBtn:hasPublishBtn,smsVisible:smsVisible," +
            "reupload:body.indexOf('重新上传')>=0,uploadFailed:body.indexOf('上传失败')>=0," +
            "verifyPrompt:smsVisible||body.indexOf('短信验证')>=0||body.indexOf('安全验证')>=0," +
            "rejected:body.indexOf('发布失败')>=0||body.indexOf('提交失败')>=0||body.indexOf('操作过于频繁')>=0," +
            "btnTexts:buttons.slice(0,12).map(function(b){return (b.innerText||'').trim();})" +
            "});" +
            "}catch(e){return JSON.stringify({error:String(e)});}})()";

    /** Return the QR image src (data URL) as a plain string, or "". */
    public static final String JS_FETCH_QR = "(function(){try{" +
            "var qrSels=" + jsStringArray(QR_SELECTORS) + ";" +
            "for(var i=0;i<qrSels.length;i++){var el=document.querySelector(qrSels[i]);if(el&&el.getAttribute('src'))return String(el.getAttribute('src'));}" +
            "return '';}catch(e){return 'err:'+e;}})()";

    /** Click the expired-QR refresh box if present (same parent-click strategy as desktop). */
    public static final String JS_REFRESH_QR =
            "(function(){try{var nodes=document.querySelectorAll('div,span,p');" +
            "for(var i=0;i<nodes.length;i++){if((nodes[i].innerText||'').trim()==='二维码失效'){var p=nodes[i].parentElement||nodes[i];p.click();return 'clicked';}}" +
            "return 'not_found';}catch(e){return 'err:'+e;}})()";

    /** Click the file input to trigger WebView's file chooser. */
    public static final String JS_CLICK_UPLOAD_INPUT =
            "(function(){try{var sels=" + jsStringArray(UPLOAD_INPUT_SELECTORS) + ";" +
            "var el=null;for(var i=0;i<sels.length;i++){el=document.querySelector(sels[i]);if(el)break;}" +
            "if(!el)return 'not_found';el.click();return 'clicked';}catch(e){return 'err:'+e;}})()";

    /**
     * Locate the visible upload entry (button "上传视频", drop zone "点击上传", or the
     * file input itself) and return its viewport centre + CSS viewport size as JSON so the
     * host can synthesize a touch tap (JS click has no user activation -> file chooser blocked).
     */
    public static final String JS_UPLOAD_TAP_TARGET =
            "(function(){try{" +
            "function vis(el){if(!el)return false;var r=el.getBoundingClientRect();if(r.width<2||r.height<2)return false;" +
            "var cs=getComputedStyle(el);if(cs.display==='none'||cs.visibility==='hidden'||parseFloat(cs.opacity||'1')<0.05)return false;" +
            "return r.bottom>0&&r.top<window.innerHeight&&r.right>0&&r.left<window.innerWidth;}" +
            "function pack(el,kind){var r=el.getBoundingClientRect();return JSON.stringify({ok:true,kind:kind," +
            "x:r.left+r.width/2,y:r.top+r.height/2,innerW:window.innerWidth,innerH:window.innerHeight," +
            "tag:String(el.tagName||''),text:String(el.innerText||'').trim().slice(0,24)});}" +
            "var cands=document.querySelectorAll('button,[role=\"button\"],div,a,span');" +
            "for(var i=0;i<cands.length;i++){var el=cands[i];if((el.innerText||'').trim()==='上传视频'&&vis(el))return pack(el,'text_upload_video');}" +
            "for(var i=0;i<cands.length;i++){var el=cands[i];if((el.innerText||'').trim().indexOf('点击上传')>=0&&vis(el))return pack(el,'text_drop_zone');}" +
            "var sels=" + jsStringArray(UPLOAD_INPUT_SELECTORS) + ";" +
            "for(var k=0;k<sels.length;k++){var el=document.querySelector(sels[k]);if(el&&vis(el))return pack(el,'file_input');}" +
            "return JSON.stringify({ok:false,innerW:window.innerWidth,innerH:window.innerHeight});" +
            "}catch(e){return JSON.stringify({ok:false,err:String(e)});}})()";

    /** Fill title (native setter + input event) and description + tags (execCommand insertText). */
    public static String jsFillFields(String title, String desc, String[] tags) {
        StringBuilder tagTyping = new StringBuilder();
        if (tags != null) {
            for (String tag : tags) {
                if (tag == null || tag.trim().isEmpty()) continue;
                tagTyping.append("document.execCommand('insertText',false,")
                        .append(jsString(" #" + tag.trim())).append(");");
            }
        }
        return "(function(){try{" +
                "var t=document.querySelector('input[placeholder*=\"填写作品标题\"]');" +
                "if(!t)return 'title_missing';" +
                "t.focus();" +
                "var setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;" +
                "setter.call(t," + jsString(title) + ");" +
                "t.dispatchEvent(new Event('input',{bubbles:true}));" +
                "t.dispatchEvent(new Event('change',{bubbles:true}));" +
                "var d=document.querySelector('div.zone-container[contenteditable=\"true\"]');" +
                "if(!d)return 'desc_missing';" +
                "d.focus();" +
                "var range=document.createRange();range.selectNodeContents(d);" +
                "var sel=window.getSelection();sel.removeAllRanges();sel.addRange(range);" +
                "document.execCommand('delete',false,null);" +
                (desc == null || desc.trim().isEmpty() ? "" : "document.execCommand('insertText',false," + jsString(desc.trim()) + ");") +
                tagTyping +
                "t.blur();d.blur();" +
                "return 'filled';" +
                "}catch(e){return 'err:'+e;}})()";
    }

    /** Remove onboarding overlays, then click the exact "发布" button. */
    public static final String JS_CLICK_PUBLISH =
            "(function(){try{" +
            "document.querySelectorAll('.shepherd-element, .shepherd-modal-overlay-container, [class*=\"mention-wrapper\"]').forEach(function(e){e.remove();});" +
            "var btns=document.querySelectorAll('button');var target=null;" +
            "for(var i=0;i<btns.length;i++){var b=btns[i];if((b.innerText||'').trim()==='发布'&&b.getBoundingClientRect().width>0){target=b;break;}}" +
            "if(!target)return 'not_found';" +
            "if(target.disabled||/disabled/.test(String(target.className||'')))return 'disabled';" +
            "target.click();" +
            "return 'clicked';}catch(e){return 'err:'+e;}})()";

    // ------------------------------------------------------------ classification

    public static boolean isLoggedInUrl(String href) {
        return href != null && href.contains(LOGGED_IN_URL_FRAGMENT);
    }

    public static boolean isPublishSuccessUrl(String href) {
        return href != null && href.contains(UPLOAD_SUBMITTED_URL_FRAGMENT);
    }

    /** True when the probe clearly shows a login wall (QR or phone login form). */
    public static boolean looksLikeLoginWall(org.json.JSONObject s) {
        if (s == null) return false;
        if (s.optBoolean("loggedIn", false)) return false;
        return s.optBoolean("scanLogin", false)
                || s.optBoolean("phoneLogin", false)
                || s.optBoolean("qrContainer", false)
                || !s.optString("qrSig", "").isEmpty();
    }
}