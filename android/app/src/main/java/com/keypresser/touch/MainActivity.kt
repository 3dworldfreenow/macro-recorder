package com.keypresser.touch

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Base64
import android.view.View
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * KeyPresser for Android: the same window as "New look" on the PC (the same
 * HTML page), talking to the engine inside the app instead of a PC server.
 */
class MainActivity : Activity() {
    private lateinit var web: WebView
    private val main = Handler(Looper.getMainLooper())
    private var pendingEdit = -1

    inner class Bridge {
        @JavascriptInterface
        fun call(method: String, path: String, body: String): String = Api.call(method, path, body)
    }

    @SuppressLint("SetJavaScriptEnabled", "AddJavascriptInterface")
    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        Store.init(this)
        Api.ctx = applicationContext
        Api.activity = this
        Api.version = try { packageManager.getPackageInfo(packageName, 0).versionName ?: "2.0" } catch (e: Exception) { "2.0" }
        Engine.onDone = { _ -> Remote.poke() }
        Remote.ensure(applicationContext)
        window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS)
        WebView.setWebContentsDebuggingEnabled(true)
        web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.settings.allowFileAccess = false
        web.settings.textZoom = 100
        web.addJavascriptInterface(Bridge(), "KPB")
        web.webChromeClient = WebChromeClient()
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                if (pendingEdit >= 0) {
                    val i = pendingEdit; pendingEdit = -1
                    main.postDelayed({ web.evaluateJavascript("editStep($i)", null) }, 900)
                }
            }
        }
        setContentView(web)
        handle(intent)
        load()
    }

    private fun load() {
        val html = assets.open("main.html").bufferedReader().readText()
        val shim = """<script>
window.KPAndroid=true;
(function(){const _f=window.fetch.bind(window);
window.fetch=function(u,o){u=String(u);if(u.startsWith('/api/')){const m=(o&&o.method)||'GET',b=(o&&typeof o.body=='string')?o.body:'';
 return new Promise(res=>setTimeout(()=>{let t;try{t=KPB.call(m,u,b)}catch(e){t=JSON.stringify({ok:false,msg:String(e)})}
 res(new Response(t,{status:200,headers:{'Content-Type':'application/json'}}))},0))}return _f(u,o)}})();
</script>"""
        val page = html.replaceFirst("<head>", "<head>$shim")
        web.loadDataWithBaseURL("https://keypresser.app/", page, "text/html", "utf-8", null)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
        if (pendingEdit >= 0) {
            val i = pendingEdit; pendingEdit = -1
            main.postDelayed({ web.evaluateJavascript("editStep($i)", null) }, 600)
        }
    }

    override fun onResume() {
        super.onResume()
        Api.activity = this
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        web.evaluateJavascript("(function(){const o=document.querySelector('.ovl');if(o){o.remove();return 1}return 0})()") { r ->
            if (r != "1") moveTaskToBack(true)
        }
    }

    // ---------------------------------------------------------------- run
    fun startRun(seq: JSONObject? = null, test: Boolean = false, delay: Int? = null) {
        if (KPService.inst == null) {
            Engine.status = "✖ Turn on Accessibility for KeyPresser (⋯ → Accessibility)"
            Engine.rev++
            openAccessibility()
            return
        }
        Overlay.showPanel(this)
        Engine.start(this, seq, test, delay ?: if (test) 1 else null)
        main.postDelayed({ moveTaskToBack(true) }, 250)       // show the app it works on
    }

    fun goBack() { moveTaskToBack(true) }

    fun comeBack() {
        startActivity(Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT))
    }

    fun openAccessibility() {
        try { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) } catch (_: Exception) {}
    }

    // ---------------------------------------------------------------- tests / import
    private fun decode(b64: String): JSONObject? = try {
        JSONObject(String(Base64.decode(b64, Base64.DEFAULT)))
    } catch (e: Exception) { null }

    /** A project (PC format) or one sequence { loops, steps } -> project "Test". */
    private fun importTest(d: JSONObject) {
        val proj = if (d.has("seqs")) d else {
            var steps = d.optJSONArray("steps") ?: JSONArray()
            val old = setOf("tap", "nav", "text")
            if ((0 until steps.length()).any { steps.getJSONObject(it).optString("type") in old }) steps = Store.convertOld(steps)
            JSONObject().put("keypresser_project", 1).put("cur", 0).put("pvars", d.optJSONObject("vars") ?: JSONObject())
                .put("seqs", JSONArray().put(JSONObject().put("name", d.optString("name", "Test"))
                    .put("loops", d.opt("loops")?.toString() ?: "1").put("steps", steps)))
        }
        Store.write("Test", proj)
        Proj.open("Test")
        Engine.rev++
    }

    private fun handle(i: Intent?) {
        if (i == null) return
        if (i.getBooleanExtra("kp_log", false)) {
            val f = File(filesDir, "run_log.txt"); f.delete(); Engine.logFile = f
        }
        i.getStringExtra("kp_remote_b64")?.let { decode(it)?.let { d -> Remote.save(d) } }
        i.getStringExtra("kp_import_b64")?.let { decode(it)?.let { d -> importTest(d) } }
        i.getStringExtra("kp_run_b64")?.let { s ->
            decode(s)?.let { d ->
                importTest(d)
                val delay = i.getIntExtra("kp_delay", 2)
                main.postDelayed({ startRun(delay = delay) }, 800)
            }
        }
        if (i.getBooleanExtra("kp_open_editor", false)) pendingEdit = i.getIntExtra("kp_editor_index", 0)
        i.removeExtra("kp_run_b64"); i.removeExtra("kp_import_b64")
    }
}
