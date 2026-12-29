package com.keypresser.touch

import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import android.os.Handler
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * ☁ The phone talks to your KeyPresser server exactly like a PC does:
 * signed heartbeat with status, commands in, screen pictures only while
 * someone watches in ⚡ Live.
 */
object Remote {
    lateinit var ctx: Context
    private val main = Handler(Looper.getMainLooper())
    @Volatile var connected = false
    @Volatile var err = ""
    @Volatile var live = false
    @Volatile var pics = false
    @Volatile private var every = 15.0
    @Volatile private var shotEvery = 1.5
    @Volatile private var shotNow = false
    @Volatile private var clockOff = 0.0
    private var started = false
    private val wake = Object()
    private val inq = LinkedBlockingQueue<JSONObject>()
    private var lastHash = ""

    // ------------------------------------------------------------ settings
    fun cfg0(): JSONObject = cfg()
    private fun cfg(): JSONObject = Store.settings.optJSONObject("remote")
        ?: JSONObject().also { Store.settings.put("remote", it) }
    val url get() = cfg().optString("url").trim().trimEnd('/')
    val token get() = cfg().optString("token").trim()
    val on get() = cfg().optBoolean("on") && url.isNotEmpty() && token.isNotEmpty()
    val keys get() = cfg().optBoolean("keys")

    fun save(c: JSONObject) {
        Store.settings.put("remote", JSONObject().put("url", c.optString("url").trim())
            .put("token", c.optString("token").trim()).put("on", c.optBoolean("on")).put("keys", c.optBoolean("keys")))
        Store.saveSettings()
        poke()
    }

    fun poke() = synchronized(wake) { wake.notifyAll() }
    private fun sleepWake(sec: Double) = synchronized(wake) { wake.wait(maxOf(1L, (sec * 1000).toLong())) }

    @Synchronized fun ensure(c: Context) {
        ctx = c.applicationContext
        if (started) return
        started = true
        thread("kp hb") { hbLoop() }
        thread("kp wait") { waitLoop() }
        thread("kp shot") { shotLoop() }
        thread("kp input") { while (true) { val c2 = inq.take(); run(c2) } }
        thread("kp watch") {                 // tell the server at once when a run starts / ends
            var sig = ""
            while (true) {
                Thread.sleep(250)
                val now = "${Engine.running}|${Engine.paused}|${Engine.liveStep}"
                if (now != sig) { sig = now; if (on && connected) poke() }
            }
        }
    }

    private fun thread(n: String, f: () -> Unit) = Thread({
        while (true) try { f(); return@Thread } catch (e: Throwable) { Thread.sleep(2000) }
    }, n).apply { isDaemon = true; start() }

    // ------------------------------------------------------------ 🔐 signing
    private fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
    private fun sha(b: ByteArray) = hex(MessageDigest.getInstance("SHA-256").digest(b))

    fun sign(method: String, path: String, body: ByteArray?, tok: String = token): Map<String, String> {
        val t = (System.currentTimeMillis() / 1000.0 + clockOff).toLong().toString()
        val nb = ByteArray(12).also { SecureRandom().nextBytes(it) }
        val nonce = hex(nb)
        val msg = listOf(method.uppercase(), path, t, nonce, sha(body ?: ByteArray(0))).joinToString("\n")
        val mac = Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(tok.toByteArray(), "HmacSHA256")) }
        return mapOf("X-KP-Id" to sha(tok.toByteArray()).take(16), "X-KP-Time" to t,
            "X-KP-Nonce" to nonce, "X-KP-Sig" to hex(mac.doFinal(msg.toByteArray())))
    }

    class ServerError(msg: String) : Exception(msg)

    fun http(method: String, path: String, body: ByteArray? = null, ctype: String = "application/json",
             timeout: Int = 20, extra: Map<String, String> = emptyMap(),
             u: String = url, tok: String = token, again: Boolean = true): JSONObject {
        val c = try { URL(u + path).openConnection() as HttpURLConnection }
            catch (e: Exception) { throw ServerError("bad server address") }
        try {
            c.requestMethod = method
            c.connectTimeout = 10000; c.readTimeout = timeout * 1000
            for ((k, v) in sign(method, path, body, tok)) c.setRequestProperty(k, v)
            for ((k, v) in extra) c.setRequestProperty(k, v)
            if (body != null) {
                c.doOutput = true
                c.setRequestProperty("Content-Type", ctype)
                c.setFixedLengthStreamingMode(body.size)
                c.outputStream.use { it.write(body) }
            }
            val code = c.responseCode
            val txt = (if (code >= 400) c.errorStream else c.inputStream)?.bufferedReader()?.readText() ?: ""
            val d = try { JSONObject(txt.ifEmpty { "{}" }) } catch (e: Exception) { JSONObject() }
            if (code == 401) {
                if (d.optString("error") == "clock" && d.has("time") && again) {
                    clockOff = d.optDouble("time") - System.currentTimeMillis() / 1000.0
                    return http(method, path, body, ctype, timeout, extra, u, tok, false)
                }
                throw ServerError("server says: " + d.optString("error", "wrong token"))
            }
            if (code >= 400) throw ServerError("server error $code")
            if (d.has("time")) clockOff += 0.3 * (d.optDouble("time") - System.currentTimeMillis() / 1000.0 - clockOff)
            return d
        } catch (e: ServerError) { throw e }
        catch (e: Exception) { throw ServerError("cannot reach server (${e.message ?: e.javaClass.simpleName})") }
        finally { c.disconnect() }
    }

    private fun json(o: JSONObject) = o.toString().toByteArray()

    // ------------------------------------------------------------ status
    fun snapshot(): JSONObject {
        val run = Engine.running
        val st = Engine.status
        val vars = JSONObject()
        val lv = if (run) Engine.liveVars else null
        if (lv != null) for ((k, v) in lv.entries.take(60)) vars.put(k, K.fmt(v).take(200))
        else synchronized(Proj.lock) { for ((k, v) in Proj.rawVars().entries.take(60)) vars.put(k, v.take(200)) }
        val counts = JSONObject()
        Engine.counts.split("·").map { it.trim() }.filter { it.isNotEmpty() }.forEach { p ->
            val i = p.lastIndexOf(' ')
            if (i > 0) counts.put(p.substring(0, i).trim(), p.substring(i + 1).trim().toIntOrNull() ?: 0)
        }
        val seq = synchronized(Proj.lock) { try { Proj.seq().optString("name") } catch (e: Exception) { "" } }
        return JSONObject().put("version", "android " + Api.version)
            .put("pc", "📱 " + (Build.MANUFACTURER.replaceFirstChar { it.uppercase() } + " " + Build.MODEL).trim())
            .put("android", true)
            .put("state", if (run && Engine.paused) "paused" else if (run) "running" else "stopped")
            .put("project", Proj.name).put("sequence", seq)
            .put("step", if (run) Engine.liveStep else "").put("status", st)
            .put("read", (Engine.read?.optString("text") ?: "").take(300))
            .put("error", if (st.startsWith("✖")) st else "")
            .put("vars", vars).put("counts", counts)
            .put("projects", JSONArray(Store.list())).put("keys_allowed", keys)
            .put("steppics", "off").put("started", if (run) Engine.startedAt else JSONObject.NULL)
            .put("live", live).put("access", KPService.inst != null).put("update", JSONObject.NULL)
    }

    // ------------------------------------------------------------ loops
    private fun hbLoop() {
        while (true) {
            if (!on) { connected = false; live = false; sleepWake(3.0); continue }
            try {
                apply(http("POST", "/api/hb", json(snapshot()), timeout = 15))
                connected = true; err = ""
            } catch (e: Exception) {
                connected = false; live = false; err = e.message ?: "error"
                sleepWake(8.0); continue
            }
            sleepWake(if (live) 1.5 else every)
        }
    }

    private fun waitLoop() {
        while (true) {
            if (!(live && connected && on)) { Thread.sleep(300); continue }
            try { apply(http("GET", "/api/wait?t=10", timeout = 20)) } catch (e: Exception) { Thread.sleep(1000) }
        }
    }

    private fun apply(r: JSONObject) {
        val was = live
        live = r.optBoolean("live")
        pics = r.optBoolean("pics", live)
        every = r.optDouble("every", 15.0)
        if (live && !was) { shotNow = true; poke() }
        val cmds = r.optJSONArray("cmds") ?: return
        for (i in 0 until cmds.length()) {
            val c = cmds.optJSONObject(i) ?: continue
            if (c.optString("cmd") in setOf("key", "type", "click", "scroll")) inq.put(c)
            else Thread { run(c) }.start()
        }
    }

    private fun shotLoop() {
        var last = 0L
        while (true) {
            Thread.sleep(50)
            if (!(on && connected)) continue
            val gap = (maxOf(1.1, shotEvery) * 1000).toLong()          // Android allows ~1 picture a second
            val due = shotNow || (live && pics && System.currentTimeMillis() - last >= gap)
            if (!due) continue
            val forced = shotNow; shotNow = false
            last = System.currentTimeMillis()
            try {
                val (img, size) = picture(960, 50) ?: continue
                val h = sha(img)
                if (!forced && h == lastHash && shotEvery == 0.0) continue
                lastHash = h
                http("POST", "/api/shot", img, "image/jpeg", 20,
                    mapOf("X-Screen" to size, "X-Captured" to (System.currentTimeMillis() / 1000.0).toString()))
            } catch (e: Exception) { err = "screenshot: ${e.message}" }
        }
    }

    /** JPEG of the screen, at most [maxW] wide (0 = full size). */
    fun picture(maxW: Int, q: Int): Pair<ByteArray, String>? {
        val s = KPService.inst ?: return null
        var bm: Bitmap? = null
        for (k in 0 until 3) {                 // Android allows ~1 picture a second - try again
            val l = CountDownLatch(1)
            s.shot { bm = it; l.countDown() }
            l.await(5, TimeUnit.SECONDS)
            if (bm != null) break
            Thread.sleep(1100)
        }
        val b = bm ?: return null
        val size = "${b.width}x${b.height}"
        val sc = if (maxW > 0 && b.width > maxW) Bitmap.createScaledBitmap(b, maxW, b.height * maxW / b.width, true) else b
        val out = ByteArrayOutputStream()
        sc.compress(Bitmap.CompressFormat.JPEG, q, out)
        return out.toByteArray() to size
    }

    // ------------------------------------------------------------ commands
    private fun ack(c: JSONObject, ok: Boolean, msg: String) {
        try {
            http("POST", "/api/ack", json(JSONObject().put("id", c.opt("id")).put("cmd", c.optString("cmd"))
                .put("ok", ok).put("msg", msg)), timeout = 10)
        } catch (_: Exception) {}
    }

    private fun onMain(f: () -> Unit) {
        val l = CountDownLatch(1)
        main.post { try { f() } finally { l.countDown() } }
        l.await(5, TimeUnit.SECONDS)
    }

    private fun startRun() = onMain {
        val a = Api.activity
        if (a != null) a.startRun()
        else if (KPService.inst != null) { Overlay.showPanel(ctx); Engine.start(ctx) }
    }

    private fun pressKey(s: KPService, k0: String): Boolean {
        val k = k0.trim(); val low = k.lowercase()
        K.NAV_KEYS.firstOrNull { it.lowercase() == low }?.let { return s.nav(it) }
        return when {
            low == "back" || low == "esc" || low == "escape" -> s.nav("Back")
            low == "home" -> s.nav("Home")
            low.contains("enter") -> s.imeEnter()
            low == "space" -> s.typeText(" ", true, false)
            low == "backspace" || low == "delete" -> s.backspace()
            low == "tab" -> s.typeText("\t", true, false)
            low == "up" || low == "page up" -> s.swipe(540f, 700f, 540f, 1500f, 250)
            low == "down" || low == "page down" -> s.swipe(540f, 1500f, 540f, 700f, 250)
            k.length == 1 -> s.typeText(k, true, false)
            else -> false
        }
    }

    private fun filePath(rel0: String): File {
        val rel = rel0.replace("\\", "/").trim()
        if (rel == "keypresser_settings.json") return File(Store.dir, "settings.json")
        if (rel.startsWith("projects/") && rel.lowercase().endsWith(".json")) {
            val n = rel.substring(9, rel.length - 5)
            if (n.isNotEmpty() && !n.contains("/") && !n.contains("..") && Store.safeName(n) == n) return Store.file(n)
        }
        throw IllegalArgumentException("that file can't be opened from the server")
    }

    fun run(c: JSONObject) {
        val n = c.optString("cmd")
        try {
            val s = KPService.inst
            when (n) {
                "key", "type", "click", "scroll" -> {
                    if (!keys) return ack(c, false, "remote taps are OFF on this phone (☁ Connect → Allow)")
                    if (s == null) return ack(c, false, "Accessibility is off for KeyPresser on the phone")
                    val dm = ctx.resources.displayMetrics
                    var (w, h) = dm.widthPixels to dm.heightPixels
                    s.rootSize()?.let { w = it.first; h = it.second }
                    val msg = when (n) {
                        "key" -> { val k = c.optString("key"); if (pressKey(s, k)) k else return ack(c, false, "“$k” is not a phone key") }
                        "type" -> { val t = c.optString("text"); s.typeText(t, true, false); "${t.length} letters" }
                        "scroll" -> {
                            val dy = c.optInt("dy").coerceIn(-30, 30)
                            val x = (c.optDouble("fx", 0.5) * w).toFloat(); val y = (c.optDouble("fy", 0.5) * h).toFloat()
                            val d = (if (dy > 0) 1 else -1) * minOf(h * 0.35f, 120f * Math.abs(dy))
                            s.swipe(x, (y - d / 2).coerceIn(5f, h - 5f), x, (y + d / 2).coerceIn(5f, h - 5f), 300); "scroll $dy"
                        }
                        else -> {
                            val x = (c.optDouble("fx") * w).toFloat(); val y = (c.optDouble("fy") * h).toFloat()
                            val b = c.optString("button", "left").lowercase()
                            when (b) {
                                "move" -> return ack(c, true, "no mouse on a phone")
                                "right" -> s.tap(x, y, "Long press")
                                "double" -> s.tap(x, y, "Double tap")
                                else -> s.tap(x, y)
                            }
                            "tap at ${x.toInt()},${y.toInt()}"
                        }
                    }
                    shotNow = live
                    return ack(c, true, msg)
                }
                "shot" -> {
                    if (KPService.inst == null) return ack(c, false, "Accessibility is off for KeyPresser on the phone")
                    if (Build.VERSION.SDK_INT < 30) return ack(c, false, "screen pictures need Android 11 or newer")
                    if (c.optBoolean("hd")) {
                        val (img, size) = picture(0, 90) ?: return ack(c, false, "the phone gave no picture")
                        http("POST", "/api/hd?size=$size", img, "image/jpeg", 60)
                        return ack(c, true, "HD picture $size, ${img.size / 1024} KB")
                    }
                    if (c.has("every")) shotEvery = maxOf(0.0, c.optDouble("every", 1.5))
                    shotNow = true
                    return ack(c, true, "picture sent")
                }
            }
            val (ok, msg) = exec(c)
            if (n == "get_file" && ok && msg is JSONObject) {
                http("POST", "/api/file", json(msg), timeout = 60)
                ack(c, true, "sent ${msg.optString("text").length / 1024 + 1} KB")
            } else ack(c, ok, msg.toString())
            poke()
        } catch (e: Exception) { ack(c, false, "error: ${e.message}") }
    }

    private fun exec(c: JSONObject): Pair<Boolean, Any> {
        val n = c.optString("cmd")
        val run = Engine.running
        when (n) {
            "start" -> {
                if (run) return true to "already running"
                if (KPService.inst == null) return false to "Accessibility is off for KeyPresser on the phone"
                startRun(); Thread.sleep(300)
                return Engine.running to (if (Engine.running) "started" else "could not start (no steps?)")
            }
            "stop" -> { if (!run) return true to "was not running"; Engine.stop(); return true to "stopping" }
            "pause", "resume" -> {
                if (!run) return false to "not running"
                if ((n == "pause") != Engine.paused) Engine.togglePause()
                return true to (if (n == "pause") "paused" else "resumed")
            }
            "restart_project" -> {
                if (run) { Engine.stop(); repeat(100) { if (Engine.running) Thread.sleep(100) } }
                synchronized(Proj.lock) { Proj.data.put("cur", 0); Proj.save() }
                startRun()
                return true to "restarting the project from step 1"
            }
            "open_project" -> {
                val name = c.optString("name")
                if (name !in Store.list()) return false to "no project “$name” on this phone"
                if (run) { Engine.stop(); repeat(100) { if (Engine.running) Thread.sleep(100) } }
                synchronized(Proj.lock) { Proj.open(name) }
                Engine.rev++
                startRun()
                return true to "opening “$name”"
            }
            "restart_app" -> return true to "a phone app does not need a restart"
            "set_var" -> {
                val nm = c.optString("name").trim(); val v = c.optString("value")
                if (!K.VAR_RE.matches(nm)) return false to "bad variable name"
                synchronized(Proj.lock) {
                    val g = Proj.gvars(); val p = Proj.pvars()
                    if (g.has(nm) && !p.has(nm)) { g.put(nm, v); Store.saveSettings() } else { p.put(nm, v); Proj.save() }
                }
                Engine.rev++
                return true to (if (run) "$nm = $v (saved - used from the next run)" else "$nm = $v (saved)")
            }
            "run_step" -> {
                if (run) return false to "KeyPresser is running - stop it first"
                if (KPService.inst == null) return false to "Accessibility is off for KeyPresser on the phone"
                var st: JSONObject? = c.optJSONObject("step")
                if (st == null) {
                    val p = c.optJSONArray("path") ?: return false to "which step?"
                    var l = synchronized(Proj.lock) { Proj.steps() }
                    for (k in 0 until p.length()) {
                        val j = p.optInt(k, -1) - (if (c.optBoolean("one_based")) 1 else 0)
                        if (j !in 0 until l.length()) return false to "there is no such step in this sequence"
                        st = l.getJSONObject(j)
                        l = st.optJSONArray("steps") ?: JSONArray()
                    }
                }
                val s2 = try { K.validateStep(K.copy(st!!)) } catch (e: IllegalArgumentException) { return false to "✖ ${e.message}" }
                if (s2.optString("type") != "wait") s2.put("amin", 0).put("amax", 0)
                val seq = JSONObject().put("name", "Test").put("loops", "1").put("steps", JSONArray().put(s2))
                val d = c.optInt("delay", 1).coerceIn(0, 30)
                val title = s2.optString("name").ifEmpty { K.describe(s2) }
                val before = synchronized(Proj.lock) { HashMap(Proj.rawVars()) }
                onMain {
                    val a = Api.activity
                    if (a != null) a.startRun(seq, true, d) else { Overlay.showPanel(ctx); Engine.start(ctx, seq, true, d) }
                }
                Thread { report(c.opt("id"), title, s2.optString("type"), before, d) }.start()
                return true to "▶ running once: $title"
            }
            "steppics" -> return false to "📷 step pictures are not on the phone yet"
            "skip_step", "next_loop", "goto_step" -> return false to "not on the phone yet"
            "check_update", "update_app" -> return false to "phone updates come in the next stage"
            "get_file" -> {
                val f = filePath(c.optString("path"))
                if (!f.exists()) return false to "the file is not there"
                return true to JSONObject().put("path", c.optString("path")).put("text", f.readText())
                    .put("mtime", f.lastModified() / 1000.0)
            }
            "put_file" -> {
                val rel = c.optString("path"); val f = filePath(rel)
                val text = c.optString("text")
                val d = try { JSONObject(text) } catch (e: Exception) { return false to "not valid JSON: ${e.message}" }
                val isSet = rel == "keypresser_settings.json"
                if (isSet) {
                    d.put("remote", cfg()); d.put("gemini_key", Store.settings.optString("gemini_key"))
                } else if (d.optJSONArray("seqs") == null) return false to "this is not a KeyPresser project (no \"seqs\" list)"
                else if (!d.has("keypresser_project")) d.put("keypresser_project", 1)
                val cur = isSet || f.absolutePath == Store.file(Proj.name).absolutePath
                if (cur && run && !c.optBoolean("force")) return false to "KeyPresser is running - stop it first, or tick “stop and restart”"
                if (cur && run) { Engine.stop(); repeat(100) { if (Engine.running) Thread.sleep(100) } }
                val isNew = !f.exists()
                if (!isNew) f.copyTo(File(f.path + ".bak"), true)
                synchronized(Proj.lock) {
                    if (isSet) { Store.settings = d; Store.saveSettings(); Proj.open(d.optString("project", Proj.name)) }
                    else { f.parentFile?.mkdirs(); f.writeText(d.toString(1)); if (cur) Proj.open(Proj.name) }
                    Unit
                }
                Engine.rev++
                return true to (if (isNew) "saved - new project “${rel.substring(9, rel.length - 5)}”" else if (cur) "saved - loaded now" else "saved")
            }
        }
        return false to "unknown command"
    }

    /** 📋 Watch a ▶ Run from the server and send what it did, read and set. */
    private fun report(id: Any?, title: String, type: String, before: Map<String, String>, delay: Int) {
        val t0 = System.currentTimeMillis()
        val did = JSONArray(); val reads = JSONArray()
        var lastSt = ""; var lastRead = ""; var vars: Map<String, Any>? = null
        val end = t0 + (delay + 6) * 1000L
        while (!Engine.running && System.currentTimeMillis() < end) Thread.sleep(100)
        while (true) {
            val st = Engine.status
            if (st.isNotEmpty() && st != lastSt && did.length() < 300) { did.put(st.take(600)); lastSt = st }
            Engine.read?.let { r ->
                val k = r.toString()
                if (k != lastRead && reads.length() < 60) {
                    lastRead = k
                    reads.put(JSONObject().put("text", r.optString("full", r.optString("text")))
                        .put("ok", r.optBoolean("ok")).put("src", "screen")
                        .put("rule", Engine.liveDesc).put("action", r.optString("action")))
                }
            }
            Engine.liveVars?.let { vars = HashMap(it) }
            if (!Engine.running) break
            Thread.sleep(150)
        }
        val endText = Engine.status
        Engine.lastVars?.let { vars = it }
        val changed = JSONArray()
        for ((k, v) in vars ?: emptyMap()) {
            if (k in setOf("loop", "rep", "index")) continue
            val nv = if (v is String) v else K.fmt(v)
            val ov = before[k]
            if (ov == null || ov != nv) changed.put(JSONObject().put("name", k).put("old", ov ?: JSONObject.NULL).put("new", nv.take(20000)))
        }
        val r = JSONObject().put("id", id).put("title", title).put("type", type).put("did", did).put("reads", reads)
            .put("changed", changed).put("end", endText).put("ok", endText.startsWith("✔"))
            .put("took", Math.round((System.currentTimeMillis() - t0) / 100.0) / 10.0)
        try {
            Thread.sleep(400)
            picture(1000, 60)?.let { r.put("pic", android.util.Base64.encodeToString(it.first, android.util.Base64.NO_WRAP)) }
        } catch (_: Exception) {}
        try { http("POST", "/api/runresult", json(r), timeout = 30) } catch (_: Exception) {}
    }

    /** ✔ Test connection with these settings (does not save them). */
    fun test(u: String, tok: String): Pair<Boolean, String> = try {
        http("POST", "/api/hb", json(snapshot()), timeout = 10, u = u.trim().trimEnd('/'), tok = tok.trim())
        true to "✔ The server answered - it works"
    } catch (e: Exception) { false to "✖ ${e.message}" }
}
