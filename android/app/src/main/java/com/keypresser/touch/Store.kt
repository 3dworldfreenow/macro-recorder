package com.keypresser.touch

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Projects are files like on the PC: files/projects/<name>.json
 *   { "keypresser_project": 1, "seqs": [ … ], "cur": 0, "pvars": { … } }
 * Settings: files/settings.json (open project, global variables, keys…).
 */
object Store {
    lateinit var dir: File
    var settings = JSONObject()
    private val lock = Any()

    fun init(ctx: Context) {
        synchronized(lock) {
            if (::dir.isInitialized) return
            dir = ctx.filesDir
            settings = try { JSONObject(File(dir, "settings.json").readText()) } catch (e: Exception) { JSONObject() }
            projDir()
            if (list().isEmpty()) migrateOld()
            if (list().isEmpty()) write("Phone", newProject())
            if (settings.optString("project").isEmpty() || read(settings.optString("project")) == null)
                settings.put("project", list().first())
            Proj.open(settings.optString("project"))
        }
    }

    fun projDir(): File = File(dir, "projects").apply { mkdirs() }

    fun safeName(s: String): String =
        s.replace(Regex("[\\\\/:*?\"<>|]+"), "-").trim().take(80).ifEmpty { "Project" }

    fun list(): List<String> = (projDir().listFiles() ?: arrayOf())
        .filter { it.name.endsWith(".json") }.map { it.name.removeSuffix(".json") }
        .sortedBy { it.lowercase() }

    fun file(name: String) = File(projDir(), safeName(name) + ".json")

    fun read(name: String): JSONObject? = try {
        val d = JSONObject(file(name).readText())
        if (d.optJSONArray("seqs") == null || d.getJSONArray("seqs").length() == 0)
            d.put("seqs", JSONArray().put(newSeq("Sequence 1")))
        d
    } catch (e: Exception) { null }

    fun write(name: String, d: JSONObject) {
        val f = file(name)
        val tmp = File(f.path + ".tmp")
        tmp.writeText(d.toString(1))
        if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f) }
    }

    fun saveSettings() {
        synchronized(lock) {
            val f = File(dir, "settings.json")
            val tmp = File(f.path + ".tmp")
            tmp.writeText(settings.toString(1))
            if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f) }
        }
    }

    fun unique(name0: String): String {
        val have = list().map { it.lowercase() }.toSet()
        val name = safeName(name0)
        if (name.lowercase() !in have) return name
        var k = 2
        while ("$name ($k)".lowercase() in have) k++
        return "$name ($k)"
    }

    fun newSeq(name: String): JSONObject =
        JSONObject().put("name", name).put("loops", "1").put("steps", JSONArray())

    fun newProject(): JSONObject = JSONObject().put("keypresser_project", 1)
        .put("seqs", JSONArray().put(newSeq("Sequence 1"))).put("cur", 0).put("pvars", JSONObject())

    // ---------------------------------------------- the first Android app's steps
    /** KeyPresser Touch 1.x kept everything in keypresser.json - bring it over. */
    private fun migrateOld() {
        val f = File(dir, "keypresser.json")
        if (!f.exists()) return
        try {
            val old = JSONObject(f.readText())
            val seqs = old.optJSONArray("seqs") ?: return
            val out = JSONArray()
            for (i in 0 until seqs.length()) {
                val q = seqs.getJSONObject(i)
                out.put(JSONObject().put("name", q.optString("name", "Sequence ${i + 1}"))
                    .put("loops", q.opt("loops")?.toString() ?: "1")
                    .put("steps", convertOld(q.optJSONArray("steps") ?: JSONArray())))
            }
            if (out.length() > 0) {
                write("Phone", JSONObject().put("keypresser_project", 1).put("seqs", out)
                    .put("cur", old.optInt("cur", 0)).put("pvars", JSONObject()))
                settings.put("delay", old.optInt("delay", 3).toString())
            }
        } catch (_: Exception) {}
    }

    /** Old step types (tap, nav, text …) -> the PC step types. */
    fun convertOld(a: JSONArray): JSONArray {
        val out = JSONArray()
        for (i in 0 until a.length()) {
            val s = a.getJSONObject(i)
            val n = when (s.optString("type")) {
                "tap" -> JSONObject().put("type", "click").put("x", s.optInt("x")).put("y", s.optInt("y"))
                    .put("button", when (s.optString("kind")) { "Double tap" -> "Double"; "Long press" -> "Right"; else -> "Left" })
                    .put("times", s.optInt("times", 1))
                "nav" -> JSONObject().put("type", "key").put("key", s.optString("nav", "Back")).put("times", s.optInt("times", 1))
                "text" -> JSONObject().put("type", "paste").put("source", "fixed").put("text", s.optString("text"))
                    .put("enter", s.optBoolean("enter")).put("how", "type")
                "find" -> JSONObject().put("type", "find").put("keyword", s.optString("keyword"))
                    .put("fmode", s.optString("mode", "Contains").lowercase()).put("whole", true)
                    .put("which", s.optString("which", "First").lowercase()).put("n", s.optInt("n", 1))
                "read" -> JSONObject().put("type", "read").put("whole", true)
                    .put("mmode", s.optString("mode", "Contains").lowercase()).put("pattern", s.optString("pattern"))
                    .put("op", s.optString("op", "=")).put("num", s.optDouble("num", 0.0))
                else -> K.copy(s)
            }
            for (k in listOf("name", "amin", "amax", "on_yes", "on_no", "yes_step", "no_step", "timeout", "pkg", "app_label",
                "url", "x2", "y2", "ms"))
                if (s.has(k) && !n.has(k)) n.put(k, s.get(k))
            out.put(n)
        }
        return out
    }
}

/** The open project. Every change is saved at once. */
object Proj {
    @Volatile var name = "Phone"
    var data: JSONObject = Store.newProject()
    val lock = Any()

    fun open(n: String): Boolean {
        val d = Store.read(n) ?: return false
        synchronized(lock) {
            name = n; data = d
            if (!data.has("pvars")) data.put("pvars", JSONObject())
        }
        Store.settings.put("project", n)
        Store.saveSettings()
        return true
    }

    fun save() = synchronized(lock) { Store.write(name, data) }

    fun seqs(): JSONArray = data.getJSONArray("seqs")
    fun cur(): Int = data.optInt("cur", 0).coerceIn(0, seqs().length() - 1)
    fun seq(): JSONObject = seqs().getJSONObject(cur())
    fun steps(): JSONArray = seq().optJSONArray("steps") ?: JSONArray().also { seq().put("steps", it) }

    fun pvars(): JSONObject = data.optJSONObject("pvars") ?: JSONObject().also { data.put("pvars", it) }
    fun gvars(): JSONObject = Store.settings.optJSONObject("gvars") ?: JSONObject().also { Store.settings.put("gvars", it) }

    /** Raw values of all variables: global, then project (project wins). */
    fun rawVars(): MutableMap<String, String> {
        val m = LinkedHashMap<String, String>()
        for (o in listOf(gvars(), pvars())) for (k in o.keys()) m[k] = o.optString(k)
        return m
    }

    fun list(a: JSONArray): MutableList<JSONObject> = MutableList(a.length()) { a.getJSONObject(it) }
    fun array(l: List<JSONObject>): JSONArray = JSONArray().also { a -> l.forEach { a.put(it) } }
}
