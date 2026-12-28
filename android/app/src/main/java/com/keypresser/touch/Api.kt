package com.keypresser.touch

import android.content.Context
import android.content.Intent
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

/**
 * The same little "server" the PC window talks to (/api/state, /api/cmd …),
 * answered inside the app - so the PC's new-look page works unchanged.
 */
object Api {
    lateinit var ctx: Context
    var activity: MainActivity? = null
    private val jobs = ConcurrentHashMap<String, JSONObject>()
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var plist: List<String> = emptyList()
    @Volatile private var plistT = 0L
    var version = "2.0"

    private fun ok(msg: Any = ""): JSONObject =
        if (msg is JSONObject) JSONObject(msg.toString()).put("ok", true).also { if (!it.has("msg")) it.put("msg", "") }
        else JSONObject().put("ok", true).put("msg", msg)

    private fun no(msg: String) = JSONObject().put("ok", false).put("msg", msg)

    fun call(method: String, path0: String, body: String): String = try {
        val path = path0.substringBefore("?")
        val q = HashMap<String, String>()
        path0.substringAfter("?", "").split("&").filter { it.contains("=") }.forEach {
            q[java.net.URLDecoder.decode(it.substringBefore("="), "UTF-8")] = java.net.URLDecoder.decode(it.substringAfter("="), "UTF-8")
        }
        val out = if (method.uppercase() == "POST" && path == "/api/cmd") {
            val c = try { JSONObject(body) } catch (e: Exception) { JSONObject() }
            synchronized(Proj.lock) { cmd(c) }
        } else synchronized(Proj.lock) { get(path, q) }
        out.toString()
    } catch (e: Throwable) {
        JSONObject().put("ok", false).put("msg", "error: ${e.message}").toString()
    }

    // ------------------------------------------------------------ GET
    private fun projects(): List<String> {
        if (System.currentTimeMillis() - plistT > 3000) { plist = Store.list(); plistT = System.currentTimeMillis() }
        return plist
    }

    fun state(): JSONObject {
        val run = Engine.running
        val steps = JSONArray()
        val sa = Proj.steps()
        for (i in 0 until sa.length()) {
            val st = sa.getJSONObject(i)
            val a = K.fnum(st.opt("amin")); val b = K.fnum(st.opt("amax"))
            val ch = K.fnum(st.opt("chance"), 100.0)
            steps.put(JSONObject().put("name", st.optString("name"))
                .put("desc", try { K.describe(st) } catch (e: Exception) { st.optString("type") })
                .put("wait", if (a == 0.0 && b == 0.0) "" else if (a != b) "${K.fmt(a)}-${K.fmt(b)} s" else "${K.fmt(a)} s")
                .put("once", st.optString("run") == "once").put("chance", if (ch < 100) K.fmt(ch) else ""))
        }
        val seqs = JSONArray()
        val qa = Proj.seqs()
        for (i in 0 until qa.length()) seqs.put(JSONObject().put("name", qa.getJSONObject(i).optString("name"))
            .put("n", qa.getJSONObject(i).optJSONArray("steps")?.length() ?: 0))
        val q = Proj.seq()
        val projs = JSONArray(projects().let { if (Proj.name in it) it else it + Proj.name })
        val vars = JSONObject()
        val lv = if (run) Engine.liveVars else null
        if (lv != null) for ((k, v) in lv.entries.take(40)) vars.put(k, K.fmt(v).take(120))
        else for ((k, v) in Proj.rawVars().entries.take(40)) vars.put(k, v.take(120))
        val c = Engine.cd
        val live = JSONObject().put("step", if (run) Engine.liveStep else "").put("desc", if (run) Engine.liveDesc else "")
            .put("cd", if (run && c != null) JSONObject().put("left", maxOf(0.0, (c.first - System.currentTimeMillis()) / 1000.0))
                .put("total", c.second).put("what", c.third) else JSONObject.NULL)
            .put("read", if (run && Engine.read != null) Engine.read else JSONObject.NULL)
        return JSONObject().put("project", Proj.name).put("projects", projs).put("seqs", seqs).put("cur", Proj.cur())
            .put("steps", steps).put("loops", q.opt("loops")?.toString() ?: "1")
            .put("then", q.optString("then", "stop").ifEmpty { "stop" }).put("then_seq", q.optString("then_seq"))
            .put("then_project", q.optString("then_project"))
            .put("delay", Store.settings.optString("delay", "3")).put("running", run).put("paused", run && Engine.paused)
            .put("now", if (run) Engine.now else -1).put("rev", Engine.rev).put("status", Engine.status)
            .put("counts", Engine.counts).put("live", live).put("vars", vars)
            .put("remote", JSONObject().put("on", Remote.on).put("connected", Remote.connected).put("live", Remote.live))
            .put("version", version).put("zoom", Store.settings.optDouble("web_zoom", 1.0))
            .put("bg_close", true).put("autostart", false).put("update", JSONObject.NULL).put("updating", JSONObject.NULL)
            .put("mode", "sequence").put("android", true)
            .put("access", KPService.inst != null)
            .put("timers", JSONObject().put("key_on", false).put("key", "").put("kmin", "").put("kmax", "").put("limit", "")
                .put("points_on", false).put("restore", false).put("points", JSONArray()).put("links_on", false)
                .put("links", JSONArray()).put("hide", false))
    }

    @Volatile private var appsCache: JSONArray? = null
    @Volatile private var appsT = 0L
    private fun apps(): JSONArray {
        appsCache?.let { if (System.currentTimeMillis() - appsT < 60000) return it }
        val pm = ctx.packageManager
        val it = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val out = pm.queryIntentActivities(it, 0).map { ri -> ri.activityInfo.packageName to ri.loadLabel(pm).toString() }
            .distinctBy { p -> p.first }.sortedBy { p -> p.second.lowercase() }
        return JSONArray().also { a -> out.forEach { (p, l) -> a.put(JSONArray().put(p).put(l)) } }
            .also { appsCache = it; appsT = System.currentTimeMillis() }
    }

    private fun get(path: String, q: Map<String, String>): JSONObject = when (path) {
        "/api/state" -> state()
        "/api/step" -> {
            val i = q["i"]?.toIntOrNull() ?: -1
            val sa = Proj.steps()
            if (i in 0 until sa.length()) JSONObject().put("step", sa.getJSONObject(i)) else JSONObject()
        }
        "/api/job" -> jobs[q["id"] ?: ""] ?: JSONObject().put("done", false)
        "/api/vars" -> JSONObject().put("g", Proj.gvars()).put("p", Proj.pvars())
        "/api/projects" -> {
            val a = JSONArray()
            for (nm in Store.list()) {
                val d = Store.read(nm) ?: continue
                val sq = d.optJSONArray("seqs") ?: JSONArray()
                var n = 0
                for (k in 0 until sq.length()) n += sq.getJSONObject(k).optJSONArray("steps")?.length() ?: 0
                a.put(JSONObject().put("name", nm).put("seqs", sq.length()).put("steps", n))
            }
            JSONObject().put("projects", a).put("current", Proj.name)
        }
        "/api/script" -> {
            val what = q["what"] ?: "seq"
            val lines = mutableListOf<String>()
            val d: JSONObject
            if (what == "seq") {
                d = K.copy(Proj.seq()); lines += seqLines(d, Proj.cur() + 1)
            } else {
                d = JSONObject().put("vars", Proj.pvars()).put("seqs", JSONArray(Proj.seqs().toString()))
                val qa = Proj.seqs()
                for (k in 0 until qa.length()) lines += seqLines(qa.getJSONObject(k), k + 1)
            }
            JSONObject().put("json", d.toString(2)).put("text", lines.joinToString("\n"))
        }
        "/api/remote" -> JSONObject().put("url", Remote.url).put("token", Remote.token).put("on", Remote.cfg0().optBoolean("on"))
            .put("keys", Remote.keys).put("connected", Remote.connected).put("err", Remote.err)
        "/api/meta" -> {
            val vars = (Proj.rawVars().keys + listOf("loop", "rep", "index", "read")).distinct().sortedBy { it.lowercase() }
            val seqNames = JSONArray()
            for (k in 0 until Proj.seqs().length()) seqNames.put(Proj.seqs().getJSONObject(k).optString("name"))
            JSONObject().put("keys", JSONArray(K.KEYS)).put("actions", JSONArray(K.ACTIONS)).put("if_ops", JSONArray(K.IF_OPS))
                .put("vars", JSONArray(vars)).put("seqs", seqNames).put("projects", JSONArray(Store.list()))
                .put("profiles", JSONObject()).put("gemini", Store.settings.optString("gemini_key").isNotEmpty())
                .put("ai_prompt", K.AI_DEFAULT_PROMPT).put("ai_model", K.AI_DEFAULT_MODEL)
                .put("android", true).put("apps", apps())
        }
        else -> JSONObject()
    }

    private fun seqLines(q: JSONObject, k: Int): List<String> {
        val loops = q.optString("loops", "1")
        val out = mutableListOf("📂 $k. ${q.optString("name")}  (repeat ${if (loops == "0" || loops.isEmpty()) "forever" else "$loops times"})")
        fun walk(a: JSONArray, pre: String) {
            for (i in 0 until a.length()) {
                val st = a.getJSONObject(i)
                out += "  $pre${i + 1}. " + (if (st.optString("name").isNotEmpty()) "${st.optString("name")} · " else "") + K.describe(st)
                if (st.optString("type") == "group") walk(st.optJSONArray("steps") ?: JSONArray(), "$pre${i + 1}.")
            }
        }
        walk(q.optJSONArray("steps") ?: JSONArray(), "")
        out += ""
        return out
    }

    // ------------------------------------------------------------ POST /api/cmd
    private fun busy() = no("Stop first")

    fun cmd(c: JSONObject): JSONObject {
        val n = c.optString("cmd")
        val run = Engine.running
        val i = c.optInt("i", -1)
        when (n) {
            "start" -> { if (!run) main.post { activity?.startRun() ?: Engine.start(ctx) }; return ok() }
            "stop" -> { Engine.stop(); return ok() }
            "pause" -> { Engine.togglePause(); return ok() }
            "select_seq" -> {
                if (run) return busy()
                if (i in 0 until Proj.seqs().length()) { Proj.data.put("cur", i); Proj.save(); Engine.rev++ }
                return ok()
            }
            "switch_project" -> {
                if (run) return busy()
                return if (Proj.open(c.optString("name"))) { Engine.rev++; ok("📁 ${Proj.name}") } else no("✖ project not found")
            }
            "job" -> return job(c)
            "set_vars" -> {
                val g = c.optJSONObject("g") ?: JSONObject(); val p = c.optJSONObject("p") ?: JSONObject()
                for (o in listOf(g, p)) for (k in o.keys()) if (!K.VAR_RE.matches(k)) return no("✖ bad name “$k”")
                Store.settings.put("gvars", g); Store.saveSettings()
                Proj.data.put("pvars", p); Proj.save()
                return ok("✔ Variables saved")
            }
            "script_apply" -> {
                if (run) return busy()
                val what = c.optString("what", "seq")
                val d = try { JSONObject(c.optString("text")) } catch (e: Exception) {
                    try { if (what == "seq") JSONObject().put("steps", JSONArray(c.optString("text"))) else JSONObject().put("seqs", JSONArray(c.optString("text"))) }
                    catch (e2: Exception) { return no("✖ JSON problem: ${e.message}") }
                }
                if (what == "seq") {
                    val steps = d.optJSONArray("steps") ?: return no("✖ needs { \"name\": …, \"steps\": [ … ] }")
                    checkSteps(steps)?.let { return no("✖ $it") }
                    val q = Proj.seq()
                    q.put("steps", steps)
                    if (d.has("name")) q.put("name", d.optString("name"))
                    for (k in listOf("loops", "then", "then_seq", "then_project")) if (d.has(k)) q.put(k, d.get(k))
                } else {
                    val seqs = d.optJSONArray("seqs") ?: return no("✖ needs { \"seqs\": [ … ] }")
                    for (k in 0 until seqs.length()) {
                        val q = seqs.optJSONObject(k) ?: return no("✖ sequence ${k + 1} is wrong")
                        val st = q.optJSONArray("steps") ?: return no("✖ sequence ${k + 1} needs \"steps\"")
                        checkSteps(st)?.let { return no("✖ sequence ${k + 1}: $it") }
                        if (!q.has("name")) q.put("name", "Sequence ${k + 1}")
                    }
                    Proj.data.put("seqs", seqs).put("cur", 0)
                    d.optJSONObject("vars")?.let { Proj.data.put("pvars", it) }
                }
                Proj.save(); Engine.rev++
                return ok("✔ Steps updated")
            }
            "gemini_save" -> {
                Store.settings.put("gemini_key", c.optString("key").trim()); Store.saveSettings()
                return ok(if (c.optString("key").isNotBlank()) "✔ Gemini key saved" else "Gemini key removed")
            }
            "save_step" -> {
                if (run) return busy()
                val st = try { K.validateStep(c.optJSONObject("step") ?: JSONObject()) } catch (e: IllegalArgumentException) { return no("✖ ${e.message}") }
                val l = Proj.list(Proj.steps())
                val pos: Int
                if (i in l.indices) { l[i] = st; pos = i }
                else {
                    val a = c.optInt("after", -1)
                    pos = if (a < 0) l.size else minOf(l.size, a + 1)
                    l.add(pos, st)
                }
                Proj.seq().put("steps", Proj.array(l)); Proj.save(); Engine.rev++
                return ok(JSONObject().put("msg", "✔ Saved").put("i", pos))
            }
            "check_step" -> return try { ok(JSONObject().put("step", K.validateStep(c.optJSONObject("step") ?: JSONObject()))) }
                catch (e: IllegalArgumentException) { no("✖ ${e.message}") }
            "test_step_data" -> {
                if (run) return busy()
                val st = try { K.validateStep(c.optJSONObject("step") ?: JSONObject()) } catch (e: IllegalArgumentException) { return no("✖ ${e.message}") }
                if (st.optString("type") != "wait") st.put("amin", 0).put("amax", 0)
                val seq = JSONObject().put("name", "Test").put("loops", "1").put("steps", JSONArray().put(st))
                main.post { activity?.startRun(seq, true) ?: Engine.start(ctx, seq, true, 1) }
                return ok("▶ Testing this step…")
            }
            "test_step" -> {
                if (run) return busy()
                val l = Proj.list(Proj.steps())
                if (i !in l.indices) return no("")
                val st = K.copy(l[i]).also { if (it.optString("type") != "wait") it.put("amin", 0).put("amax", 0) }
                val seq = JSONObject().put("name", Proj.seq().optString("name")).put("loops", "1").put("steps", JSONArray().put(st))
                main.post { activity?.startRun(seq, true) ?: Engine.start(ctx, seq, true, 1) }
                return ok("▶ Testing step ${i + 1}…")
            }
            "delete_step" -> {
                if (run) return busy()
                val l = Proj.list(Proj.steps())
                if (i !in l.indices) return no("")
                l.removeAt(i); Proj.seq().put("steps", Proj.array(l)); Proj.save(); Engine.rev++
                return ok("Step ${i + 1} deleted")
            }
            "move_step" -> {
                if (run) return busy()
                val l = Proj.list(Proj.steps())
                val a = c.optInt("from", -1); val b = c.optInt("to", -1)
                if (a !in l.indices || b !in l.indices) return no("")
                l.add(b, l.removeAt(a)); Proj.seq().put("steps", Proj.array(l)); Proj.save(); Engine.rev++
                return ok("Moved to step ${b + 1}")
            }
            "copy_step" -> {
                if (run) return busy()
                val l = Proj.list(Proj.steps())
                if (i !in l.indices) return no("")
                l.add(i + 1, K.copy(l[i])); Proj.seq().put("steps", Proj.array(l)); Proj.save(); Engine.rev++
                return ok("Copied")
            }
            "set_loops" -> { Proj.seq().put("loops", maxOf(0, c.optInt("value", 0)).toString()); Proj.save(); Engine.rev++; return ok() }
            "set_delay" -> { Store.settings.put("delay", maxOf(0, c.optInt("value", 3)).toString()); Store.saveSettings(); return ok() }
            "set_then" -> {
                val q = Proj.seq()
                q.put("then", c.optString("then", "stop"))
                if (c.has("then_seq")) q.put("then_seq", c.optString("then_seq"))
                if (c.has("then_project")) q.put("then_project", c.optString("then_project"))
                if (q.optString("then") == "goto" && q.optString("then_seq").isEmpty()) q.put("then_seq", Proj.seqs().getJSONObject(0).optString("name"))
                Proj.save(); Engine.rev++
                return ok()
            }
            "new_seq" -> {
                if (run) return busy()
                val names = (0 until Proj.seqs().length()).map { Proj.seqs().getJSONObject(it).optString("name") }.toSet()
                var k = Proj.seqs().length() + 1
                while ("Sequence $k" in names) k++
                Proj.seqs().put(Store.newSeq("Sequence $k"))
                Proj.data.put("cur", Proj.seqs().length() - 1); Proj.save(); Engine.rev++
                return ok("＋ Sequence $k")
            }
            "seq_rename" -> {
                if (run) return busy()
                val new = c.optString("name").trim()
                if (new.isEmpty() || i !in 0 until Proj.seqs().length()) return no("")
                val old = Proj.seqs().getJSONObject(i).optString("name")
                Proj.seqs().getJSONObject(i).put("name", new)
                for (k in 0 until Proj.seqs().length()) {
                    val q = Proj.seqs().getJSONObject(k)
                    if (q.optString("then_seq") == old) q.put("then_seq", new)
                }
                Proj.save(); Engine.rev++
                return ok("✔ Renamed")
            }
            "seq_delete" -> {
                if (run) return busy()
                if (Proj.seqs().length() < 2) return no("✖ a project needs at least one sequence")
                if (i !in 0 until Proj.seqs().length()) return no("")
                val l = Proj.list(Proj.seqs()); l.removeAt(i)
                Proj.data.put("seqs", Proj.array(l)).put("cur", 0); Proj.save(); Engine.rev++
                return ok("Deleted")
            }
            "remote_save" -> { Remote.save(c); return ok("✔ Saved") }
            "web_zoom" -> { Store.settings.put("web_zoom", c.optDouble("value", 1.0).coerceIn(0.7, 1.6)); Store.saveSettings(); return ok() }
            "accessibility" -> { main.post { activity?.openAccessibility() }; return ok() }
            "set_mode", "set_timer", "classic", "keyboard", "autostart", "bg_close", "record", "seq_list" -> return ok()
        }
        if (n.startsWith("project_")) return project(n, c)
        return no("not on Android yet")
    }

    private fun checkSteps(a: JSONArray): String? {
        for (k in 0 until a.length()) {
            val st = a.optJSONObject(k) ?: return "step ${k + 1} is wrong"
            if (st.optString("type") !in K.STEP_TYPES) return "step ${k + 1}: unknown type “${st.optString("type")}”"
        }
        return null
    }

    private fun project(n: String, c: JSONObject): JSONObject {
        if (Engine.running) return busy()
        val name = Store.safeName(c.optString("name").trim())
        if (n == "project_new") {
            val nm = Store.unique(name.ifEmpty { "Project" })
            Store.write(nm, Store.newProject()); plistT = 0
            return ok(JSONObject().put("msg", "✔ Made “$nm”").put("name", nm))
        }
        if (name !in Store.list()) return no("✖ project not found")
        when (n) {
            "project_open" -> { Proj.open(name); Engine.rev++; return ok("📁 $name") }
            "project_copy" -> {
                val nm = Store.unique("$name copy"); Store.write(nm, Store.read(name)!!); plistT = 0
                return ok(JSONObject().put("msg", "✔ Copied to “$nm”").put("name", nm))
            }
            "project_delete" -> {
                if (name == Proj.name) return no("✖ This project is open - open another first")
                Store.file(name).delete(); plistT = 0
                return ok("Deleted “$name”")
            }
            "project_rename" -> {
                val new0 = Store.safeName(c.optString("new").trim())
                if (new0.isEmpty() || new0 == name) return no("")
                val new = Store.unique(new0)
                Store.file(name).renameTo(Store.file(new))
                for (other in Store.list()) {
                    val d = Store.read(other) ?: continue
                    var hit = false
                    val sq = d.optJSONArray("seqs") ?: continue
                    for (k in 0 until sq.length()) { val q = sq.getJSONObject(k); if (q.optString("then_project") == name) { q.put("then_project", new); hit = true } }
                    if (hit) Store.write(other, d)
                }
                if (name == Proj.name) Proj.open(new)
                plistT = 0; Engine.rev++
                return ok(JSONObject().put("msg", "✔ Renamed to “$new”").put("name", new))
            }
        }
        return no("unknown")
    }

    // ------------------------------------------------------------ jobs (pick on screen …)
    private fun job(c: JSONObject): JSONObject {
        val id = java.util.UUID.randomUUID().toString().take(12)
        jobs[id] = JSONObject().put("done", false)
        fun finish(r: JSONObject) { jobs[id] = r.put("done", true); main.post { activity?.comeBack() } }
        when (c.optString("kind")) {
            "pick" -> main.post {
                activity?.goBack()
                main.postDelayed({ Overlay.pick(ctx, "📍 Pick a point", { x, y -> finish(JSONObject().put("x", x).put("y", y)) },
                    { finish(JSONObject()) }) }, 500)
            }
            "box" -> main.post {
                activity?.goBack()
                main.postDelayed({ Overlay.box(ctx) { r -> finish(if (r == null) JSONObject() else JSONObject()
                    .put("x", r.centerX()).put("y", r.centerY()).put("aw", r.width()).put("ah", r.height())) } }, 500)
            }
            "show" -> main.post {
                activity?.goBack()
                val x = c.optInt("x"); val y = c.optInt("y"); val w = c.optInt("aw", 300); val h = c.optInt("ah", 60)
                main.postDelayed({ Overlay.showBox(ctx, Rect(x - w / 2, y - h / 2, x + w / 2, y + h / 2), 2500) { finish(JSONObject()) } }, 500)
            }
            "gemini_check" -> Thread {
                try { val m = Engine.models(c.optString("key")); jobs[id] = JSONObject().put("done", true).put("ok", true).put("msg", "✔ Key works (${m.size} models)") }
                catch (e: Exception) { jobs[id] = JSONObject().put("done", true).put("ok", false).put("msg", "✖ ${e.message}") }
            }.start()
            "models" -> Thread {
                try { jobs[id] = JSONObject().put("done", true).put("models", JSONArray(Engine.models(null))) }
                catch (e: Exception) { jobs[id] = JSONObject().put("done", true).put("error", e.message) }
            }.start()
            "remote_test" -> Thread {
                val (o, m) = Remote.test(c.optString("url"), c.optString("token"))
                jobs[id] = JSONObject().put("done", true).put("ok", o).put("msg", m)
            }.start()
            "gemini_key" -> jobs[id] = JSONObject().put("done", true).put("gemini", Store.settings.optString("gemini_key").isNotEmpty())
            else -> jobs[id] = JSONObject().put("done", true).put("error", "not on Android yet")
        }
        return ok(JSONObject().put("job", id))
    }
}
