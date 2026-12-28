package com.keypresser.touch

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.random.Random

/**
 * The same rules as KeyPresser on Windows: variables, formulas, text
 * matching, step descriptions and step checks. Projects are the same JSON,
 * so a project made on the PC runs here and the other way round.
 */
object K {
    val STEP_TYPES = listOf(
        "click", "key", "link", "wait", "read", "paste", "group", "find",
        "count", "set", "if", "ai", "swipe", "app"
    )
    val ACTIONS = listOf(
        "Continue", "Go to step", "Next loop", "Stop", "Next sequence",
        "Go to sequence", "Run sequence & return", "Open project"
    )
    const val IF_CHANCE = "🎲 chance %"
    val IF_OPS = listOf("=", "≠", ">", "<", "≥", "≤", "contains", IF_CHANCE)
    val NAV_KEYS = listOf("Back", "Home", "Recent apps", "Notifications", "Quick settings")
    val KEYS = listOf("Back", "Home", "Recent apps", "Enter (send)", "Notifications",
        "Quick settings", "Space")
    const val AI_DEFAULT_MODEL = "gemini-flash-latest"
    const val AI_DEFAULT_PROMPT = "Write a short, friendly reply to this email. Use at least " +
        "{min} words. Write only the reply text (no subject, no notes).\n\nEmail:\n{text}"
    val READY_MODES = linkedMapOf(
        "fallback" to "Only if the AI fails",
        "first" to "Ready replies first, else the AI",
        "only" to "Ready replies only (no AI)"
    )

    val VAR_RE = Regex("^[A-Za-z_]\\w*$")
    private val PH_RE = Regex("\\{([A-Za-z_]\\w*)\\}")
    private val RANGE_RE = Regex("^\\s*(-?\\d+)\\s*(?:-|\\.\\.|to)\\s*(-?\\d+)\\s*$")
    val NUM_RE = Regex("-?\\d[\\d,]*(?:\\.\\d+)?")

    // ------------------------------------------------------------ numbers
    fun fnum(v: Any?, d: Double = 0.0): Double = when (v) {
        null -> d
        is Number -> v.toDouble()
        is Boolean -> if (v) 1.0 else 0.0
        else -> v.toString().trim().replace(",", "").toDoubleOrNull() ?: d
    }

    fun fmt(v: Any?): String = when (v) {
        null -> ""
        is Double -> if (v.isFinite() && v == floor(v) && abs(v) < 1e15) v.toLong().toString()
            else "%.6f".format(v).trimEnd('0').trimEnd('.')
        is Float -> fmt(v.toDouble())
        is Number -> v.toString()
        else -> v.toString()
    }

    fun copy(o: JSONObject): JSONObject = JSONObject(o.toString())

    // ------------------------------------------------------------ variables
    /** '0-10' -> 0..10 ; 'a, b, c' or one per line -> a,b,c ; else [v] */
    fun varValues(v: String?): List<String> {
        val s = v ?: ""
        RANGE_RE.matchEntire(s)?.let { m ->
            val a = m.groupValues[1].toInt(); val b = m.groupValues[2].toInt()
            if (abs(b - a) <= 10000) {
                return if (b >= a) (a..b).map { it.toString() } else (a downTo b).map { it.toString() }
            }
        }
        if (s.contains(",") || s.contains("\n")) {
            val out = s.split(Regex("[,\n]")).map { it.trim() }.filter { it.isNotEmpty() }
            return if (out.isEmpty()) listOf("") else out
        }
        return listOf(s.trim())
    }

    /** '5' -> 5.0, '2.5' -> 2.5, other text stays text. */
    fun varNum(v: Any?): Any {
        if (v is Number) return v.toDouble()
        val s = v?.toString() ?: ""
        if (Regex("\\s*-?[\\d,]+(\\.\\d+)?\\s*").matches(s)) {
            s.trim().replace(",", "").toDoubleOrNull()?.let { return it }
        }
        return s
    }

    /** A copy of the step with {name} filled in (sub-steps fill when they run). */
    fun resolveVars(st: JSONObject, vars: Map<String, Any>): JSONObject {
        if (vars.isEmpty()) return st
        fun fill(x: Any?): Any? = when (x) {
            is String -> if (x.contains("{")) PH_RE.replace(x) { m ->
                val k = m.groupValues[1]
                if (vars.containsKey(k)) fmt(vars[k]) else m.value
            } else x
            is JSONArray -> JSONArray().also { a -> for (i in 0 until x.length()) a.put(fill(x.opt(i))) }
            is JSONObject -> JSONObject().also { o ->
                for (k in x.keys()) o.put(k, if (k == "steps") x.opt(k) else fill(x.opt(k)))
            }
            else -> x
        }
        val out = JSONObject()
        for (k in st.keys()) {
            val v = st.opt(k)
            out.put(k, if (k in setOf("steps", "type", "run", "accounts")) v else fill(v))
        }
        return out
    }

    fun fillText(text: String, read: String, vars: Map<String, Any>): String {
        val v = HashMap(vars)
        v["read"] = read
        return PH_RE.replace(text) { m ->
            val k = m.groupValues[1]
            if (v.containsKey(k)) fmt(v[k]) else m.value
        }.replace("\\n", "\n")
    }

    // ------------------------------------------------------------ matching
    fun kwList(kw: String?): List<String> {
        val parts = (kw ?: "").split(Regex("[|\n]")).map { it.trim() }.filter { it.isNotEmpty() }
        return if (parts.isNotEmpty()) parts else if (!kw.isNullOrEmpty()) listOf(kw) else emptyList()
    }

    private fun norm(s: String) = s.trim().replace(Regex("\\s+"), " ").lowercase()

    /** Does one screen text match the find/count keyword? (a | b = any) */
    fun kwMatch(mode: String, kw: String, text: String): Boolean {
        if (mode != "regex" && (kw.contains("|") || kw.contains("\n")))
            return kwList(kw).any { kwMatch(mode, it, text) }
        return when (mode) {
            "regex" -> try { Regex(kw, RegexOption.IGNORE_CASE).containsMatchIn(text) } catch (e: Exception) { false }
            "equals" -> kw.isNotEmpty() && norm(text) == norm(kw)
            else -> kw.isNotEmpty() && text.contains(kw, ignoreCase = true)
        }
    }

    fun pairMatches(mode: String, find: String, text: String): Boolean = kwMatch(mode, find, text)

    /** Read step rule. */
    fun textMatches(st: JSONObject, text: String): Boolean {
        val mode = st.optString("mmode", "contains")
        val pat = st.optString("pattern", "")
        if ((mode == "contains" || mode == "equals") && (pat.contains("|") || pat.contains("\n"))) {
            val hits = kwList(pat).map { a -> textMatches(copy(st).put("pattern", a), text) }
            return if (st.optBoolean("allw")) hits.all { it } else hits.any { it }
        }
        return when (mode) {
            "contains" -> if (pat.isEmpty()) text.isNotBlank() else text.contains(pat, true)
            "equals" -> norm(text) == norm(pat)
            "regex" -> try { Regex(pat, RegexOption.IGNORE_CASE).containsMatchIn(text) } catch (e: Exception) { false }
            "number" -> {
                val m = NUM_RE.find(text) ?: return false
                val v = m.value.replace(",", "").toDoubleOrNull() ?: return false
                val n = fnum(st.opt("num"))
                when (st.optString("op", "=")) {
                    ">" -> v > n; "<" -> v < n; "≥" -> v >= n; "≤" -> v <= n; else -> v == n
                }
            }
            else -> false
        }
    }

    /** The number a Read step saves. */
    fun numberFrom(st: JSONObject, text0: String): Double? {
        var text = text0
        if (st.optString("mmode") == "regex" && st.optString("pattern").isNotEmpty()) {
            try {
                val m = Regex(st.optString("pattern"), RegexOption.IGNORE_CASE).find(text)
                if (m != null) for (g in m.groupValues.drop(1)) if (g.isNotEmpty() && NUM_RE.containsMatchIn(g)) { text = g; break }
            } catch (_: Exception) {}
        }
        val m = NUM_RE.find(text) ?: return null
        return m.value.replace(",", "").toDoubleOrNull()
    }

    fun ifCheck(left: Any?, op: String, right: Any?): Boolean {
        val a = varNum(left); val b = varNum(right)
        if (op == "contains") return fmt(right).trim().lowercase() in fmt(left).trim().lowercase()
        if (a is Double && b is Double) return when (op) {
            "=" -> a == b; "≠" -> a != b; ">" -> a > b; "<" -> a < b; "≥" -> a >= b; "≤" -> a <= b; else -> false
        }
        val x = fmt(left).trim().lowercase(); val y = fmt(right).trim().lowercase()
        return when (op) {
            "=" -> x == y; "≠" -> x != y; ">" -> x > y; "<" -> x < y; "≥" -> x >= y; "≤" -> x <= y; else -> false
        }
    }

    fun setVarValue(op: String, value: String, current: Any?, vars: Map<String, Any>): Any {
        if (op == "+" || op == "-") {
            val by = try { Formula.eval(value.ifEmpty { "1" }, vars) } catch (e: Exception) { fnum(value, 1.0) }
            val cur = if (current is Double) current else fnum(current)
            return if (op == "+") cur + by else cur - by
        }
        if (op == "formula") return Formula.eval(value, vars)
        return varNum(value)
    }

    // ------------------------------------------------------------ 💬 ready replies
    fun readyText(st: JSONObject): String {
        val out = mutableListOf<String>()
        val r = st.optJSONArray("ready") ?: JSONArray()
        for (i in 0 until r.length()) {
            val o = r.getJSONObject(i)
            val reps = o.optJSONArray("replies") ?: JSONArray()
            out += o.optString("words") + " => " + (0 until reps.length()).joinToString(" || ") { reps.optString(it) }
        }
        val d = st.optJSONArray("ready_default")
        if (d != null && d.length() > 0) out += "* => " + (0 until d.length()).joinToString(" || ") { d.optString(it) }
        return out.joinToString("\n")
    }

    fun readyParse(text: String): Pair<JSONArray, JSONArray> {
        val rules = JSONArray(); val dflt = JSONArray()
        text.lines().forEachIndexed { n, line0 ->
            val line = line0.trim()
            if (line.isEmpty() || line.startsWith("#")) return@forEachIndexed
            val i = line.indexOf("=>")
            if (i < 0) throw IllegalArgumentException("ready replies line ${n + 1}: write  words => reply")
            val w = line.substring(0, i).trim()
            val reps = line.substring(i + 2).split("||").map { it.trim().replace("\\n", "\n") }.filter { it.isNotEmpty() }
            if (reps.isEmpty()) throw IllegalArgumentException("ready replies line ${n + 1}: no reply after =>")
            if (w == "*") reps.forEach { dflt.put(it) }
            else if (w.isEmpty()) throw IllegalArgumentException("ready replies line ${n + 1}: words before =>")
            else rules.put(JSONObject().put("words", w).put("replies", JSONArray(reps)))
        }
        return rules to dflt
    }

    fun readyPick(st: JSONObject, text: String): Pair<String, String> {
        val low = text.lowercase()
        val r = st.optJSONArray("ready") ?: JSONArray()
        for (i in 0 until r.length()) {
            val o = r.getJSONObject(i)
            val words = o.optString("words").split(Regex("[|\n]")).map { it.trim().lowercase() }.filter { it.isNotEmpty() }
            val ra = o.optJSONArray("replies") ?: JSONArray()
            val reps = (0 until ra.length()).map { ra.optString(it) }.filter { it.isNotBlank() }
            if (reps.isNotEmpty() && words.any { low.contains(it) }) return reps.random() to "ready reply: ${words[0]}"
        }
        val d = st.optJSONArray("ready_default") ?: JSONArray()
        val ds = (0 until d.length()).map { d.optString(it) }.filter { it.isNotBlank() }
        if (ds.isNotEmpty()) return ds.random() to "ready reply: default"
        return "" to ""
    }

    // ------------------------------------------------------------ Gmail account
    fun setGmailAccount(url: String, acc: String?): String {
        if (acc.isNullOrBlank() || !url.contains("mail.google.com")) return url
        return if (acc.contains("@"))
            url.replace(Regex("/mail/u/[^/]+/"), "/mail/u/?authuser=$acc")
        else url.replace(Regex("/mail/u/[^/#?]+"), "/mail/u/$acc")
    }

    // ------------------------------------------------------------ descriptions
    private fun setText(sp: JSONObject): String {
        val o = sp.optString("op", "="); val v = sp.optString("value", "")
        val n = sp.optString("var")
        return when (o) {
            "+" -> if (v == "1") "$n++" else "$n + $v"
            "-" -> if (v == "1") "$n--" else "$n - $v"
            else -> "$n = $v"
        }
    }

    fun actionText(st: JSONObject, ok: Boolean): String {
        val s = if (ok) "yes" else "no"
        val a = st.optString("on_$s", if (ok) "Continue" else "Stop")
        var t = when (a) {
            "Go to step" -> "go to step ${st.optInt("${s}_step", 1)}"
            "Go to sequence" -> "go to “${st.optString("${s}_seq", "?")}”"
            "Run sequence & return" -> "run “${st.optString("${s}_seq", "?")}” & come back"
            "Open project" -> "open project “${st.optString("${s}_project", "?")}”"
            else -> a.lowercase()
        }
        val sp = st.optJSONObject("${s}_set")
        if (sp != null && sp.optString("var").isNotEmpty()) t = setText(sp) + ", then " + t
        return t
    }

    private fun br(st: JSONObject) = " → ✔ ${actionText(st, true)} / ✖ ${actionText(st, false)}"

    fun describe(st: JSONObject): String {
        val t = st.optString("type")
        val times = if (st.optString("times_expr").isNotEmpty()) st.optString("times_expr")
            else st.optInt("times", 1).toString()
        var d = when (t) {
            "click" -> "👆 " + when (st.optString("button", "Left")) {
                "Right" -> "Long press"; "Double" -> "Double tap"; else -> "Tap"
            } + " (${st.optInt("x")}, ${st.optInt("y")})"
            "key" -> "⌨ ${st.optString("key")}"
            "swipe" -> "👉 Swipe (${st.optInt("x")}, ${st.optInt("y")}) → (${st.optInt("x2")}, ${st.optInt("y2")})"
            "app" -> "📱 Open ${st.optString("app_label", st.optString("pkg", "?"))}"
            "link" -> {
                val u = st.optString("url")
                if (u.contains("mail.google.com")) "✉ Gmail " + u.substringAfter("/mail/").take(80) else "🔗 $u"
            }
            "wait" -> {
                val a = fnum(st.opt("amin")); val b = fnum(st.opt("amax"))
                return "⏱ Wait ${fmt(a)}" + (if (a != b) "–${fmt(b)}" else "") + " s"
            }
            "read" -> {
                val m = st.optString("mmode", "contains")
                return "🔍 Read $m " + (if (m == "number") "${st.optString("op", "=")} ${fmt(fnum(st.opt("num")))}"
                    else "“${st.optString("pattern")}”") + br(st) +
                    (if (st.optString("save_as").isNotEmpty()) " · 📥 ${st.optString("save_as")}" else "")
            }
            "find" -> {
                val ch = fnum(st.opt("chance"), 100.0)
                var w = st.optString("which", "first")
                if (w == "number") w = "#${st.optInt("n", 1)}"
                if (w == "next to word") w = "next to “${st.optString("near")}”"
                return "🎯 Find & tap" + (if (ch < 100) " (🎲 ${fmt(ch)}%)" else "") +
                    ": ${st.optString("fmode", "contains")} “${st.optString("keyword")}” · $w" + br(st)
            }
            "count" -> {
                val nm = st.optString("save_as", "count")
                return "🔢 $nm = " + (if (st.optString("by") == "read") "read number" else "count “${st.optString("keyword")}”") +
                    when (st.optString("use")) {
                        "step" -> " · run step ${st.optInt("use_step", 1)} × ${st.optString("use_n").ifEmpty { nm }}"
                        "seq" -> " · run “${st.optString("use_seq")}” × ${st.optString("use_n").ifEmpty { nm }}"
                        else -> ""
                    } + (if (st.optString("op", "any") == "any") "" else " · if $nm ${st.optString("op")} ${fmt(fnum(st.opt("num")))}") + br(st)
            }
            "paste" -> {
                val s = if (st.optString("source") == "ocr") "📋 Paste by reading: ${st.optJSONArray("pairs")?.length() ?: 0} pair(s)"
                else "📋 Paste “" + st.optString("text").replace("\n", " ⏎ ").take(50) + "”"
                return s + (if (st.optBoolean("enter")) " + Enter" else "")
            }
            "group" -> {
                val n = st.optJSONArray("steps")?.length() ?: 0
                var g = "🗂 Group ($n sub-step${if (n == 1) "" else "s"})"
                if (st.optString("foreach").isNotEmpty()) g += " · 🔁 for each ${st.optString("foreach")}"
                val acc = st.optJSONArray("accounts")
                if (acc != null && acc.length() > 0) g += " · 👥 ${acc.length()} accounts"
                val ch = fnum(st.opt("chance"), 100.0)
                if (ch < 100) g += " · 🎲 runs ${fmt(ch)}% of the time"
                g
            }
            "set" -> {
                val o = st.optString("op_set", "=")
                return "🧮 " + (if (o == "formula") "${st.optString("var")} = ${st.optString("value")}"
                    else setText(JSONObject().put("var", st.optString("var")).put("op", o).put("value", st.optString("value")))) +
                    (if (st.optBoolean("keep")) " (kept)" else "")
            }
            "if" -> return (if (st.optString("op") == IF_CHANCE) "🔀 If 🎲 ${st.optString("value", "50")}% chance"
                else "🔀 If ${st.optString("var", "?")} ${st.optString("op", "=")} ${st.optString("value")}") + br(st)
            "ai" -> {
                val src = when (st.optString("ai_src", "box")) { "whole" -> "whole screen"; "text" -> st.optString("ai_text"); else -> "screen box" }
                val n = st.optJSONArray("ready")?.length() ?: 0
                val rm = if (n > 0 || (st.optJSONArray("ready_default")?.length() ?: 0) > 0) st.optString("ready_mode", "fallback") else ""
                val how = when (rm) {
                    "only" -> "💬 ready replies ($n rules) from $src"
                    "first" -> "💬 ready replies ($n) or AI from $src"
                    "fallback" -> "AI reply from $src (💬 $n ready if it fails)"
                    else -> "AI reply from $src"
                }
                return "🤖 $how → {${st.optString("save_as", "reply")}}" +
                    (if (rm == "only") "" else " (≥${st.optInt("min_words", 10)} words)") + br(st)
            }
            else -> "❓ $t"
        }
        if (t in listOf("click", "key", "group", "swipe") && (st.optString("times_expr").isNotEmpty() || st.optInt("times", 1) > 1))
            d += " × $times"
        return d
    }

    // ------------------------------------------------------------ step check
    private fun bad(msg: String): Nothing = throw IllegalArgumentException(msg)

    private fun regexOk(p: String, what: String = "Regex") {
        try { Regex(p) } catch (e: Exception) { bad("$what: ${e.message}") }
    }

    private fun formulaOk(e: String, what: String) {
        try { Formula.check(e) } catch (x: Exception) { bad("$what: ${x.message}") }
    }

    fun fixUrl(u: String): String {
        val s = u.trim()
        if (s.isEmpty()) return ""
        if (s.contains("://") || s.startsWith("{") || s.startsWith("intent:")) return s
        return "https://$s"
    }

    /** Check + clean a step from the editor (same rules as the PC). */
    fun validateStep(st0: JSONObject, depth: Int = 0): JSONObject {
        val st = copy(st0)
        st.remove("_pid")
        val k = st.optString("type")
        if (k !in STEP_TYPES) bad("choose what the step should do")
        val a = maxOf(0.0, fnum(st.opt("amin"))); val b = maxOf(0.0, fnum(st.opt("amax")))
        st.put("amin", minOf(a, b)).put("amax", maxOf(a, b))
        st.put("name", st.optString("name").trim())
        st.put("run", if (st.optString("run") == "once") "once" else "every")
        if (k in listOf("click", "key", "group", "swipe")) {
            val t1 = maxOf(0.0, fnum(st.opt("tmin"))); val t2 = maxOf(0.0, fnum(st.opt("tmax")))
            val tv = (st.optString("times_expr").ifEmpty { st.optString("times") }).ifEmpty { "1" }.trim()
            val n = tv.toDoubleOrNull()
            if (n != null) { st.put("times", maxOf(1, n.toInt())); st.remove("times_expr") }
            else { formulaOk(tv, "How many times"); st.put("times", 1).put("times_expr", tv) }
            st.put("tmin", minOf(t1, t2)).put("tmax", maxOf(t1, t2))
        }
        for (f in listOf("x", "y", "cx", "cy", "nx", "ny", "dx", "dy", "x2", "y2"))
            if (st.has(f)) st.put(f, fnum(st.opt(f)).toInt())
        for (f in listOf("aw", "ah")) if (st.has(f)) st.put(f, maxOf(10, fnum(st.opt(f), 300.0).toInt()))
        when (k) {
            "key" -> if (st.optString("key").isBlank()) bad("choose a key")
            "link" -> { st.put("url", fixUrl(st.optString("url"))); if (st.optString("url").isEmpty()) bad("please enter a link") }
            "app" -> if (st.optString("pkg").isBlank()) bad("choose the app to open")
            "swipe" -> st.put("ms", fnum(st.opt("ms"), 300.0).toInt().coerceIn(50, 10000))
            "read" -> {
                if (st.optString("mmode") == "regex") regexOk(st.optString("pattern"))
                if (st.optString("save_as").isNotEmpty() && !VAR_RE.matches(st.optString("save_as")))
                    bad("save the number as: one word, like n or unread")
            }
            "find" -> {
                if (st.optString("keyword").isBlank()) bad("type the word to find")
                if (st.optString("fmode") == "regex") regexOk(st.optString("keyword"))
                val ch = fnum(st.opt("chance"), 100.0).coerceIn(0.0, 100.0)
                if (ch < 100) st.put("chance", ch) else st.remove("chance")
            }
            "count" -> {
                if (!VAR_RE.matches(st.optString("save_as"))) bad("save it as: one word, like count")
                if (st.optString("by", "count") == "count" && st.optString("keyword").isBlank()) bad("type the word to count")
                if (st.optString("by") == "read") st.put("fmode", "regex")
                if (st.optString("use_n").isNotEmpty()) formulaOk(st.optString("use_n"), "N")
            }
            "paste" -> if (st.optString("source") == "ocr") {
                val pa = st.optJSONArray("pairs") ?: JSONArray()
                val keep = JSONArray()
                for (i in 0 until pa.length()) {
                    val p = pa.getJSONObject(i)
                    if (p.optString("find").isNotBlank() || p.optString("paste").isNotBlank()) keep.put(p)
                }
                if (keep.length() == 0) bad("add at least one pair")
                st.put("pairs", keep)
            }
            "group" -> {
                val subs = st.optJSONArray("steps") ?: JSONArray()
                if (subs.length() == 0) bad("add at least one sub-step")
                if (depth > 4) bad("groups inside groups: 5 levels at most")
                val clean = JSONArray()
                for (i in 0 until subs.length()) {
                    try { clean.put(validateStep(subs.getJSONObject(i), depth + 1)) }
                    catch (e: IllegalArgumentException) { bad("sub-step ${i + 1}: ${e.message}") }
                }
                st.put("steps", clean)
                val ch = fnum(st.opt("chance"), 100.0).coerceIn(0.0, 100.0)
                if (ch < 100) st.put("chance", ch) else st.remove("chance")
            }
            "set" -> {
                if (!VAR_RE.matches(st.optString("var"))) bad("write the variable name (one word, like user)")
                if (st.optString("op_set") == "formula") formulaOk(st.optString("value"), "Formula")
            }
            "if" -> {
                if (st.optString("op") == IF_CHANCE) {
                    val v = fnum(st.opt("value"), -1.0)
                    if (v < 0 || v > 100) bad("🎲 chance: write a number from 0 to 100")
                    st.put("value", fmt(v)); st.remove("var")
                } else if (!VAR_RE.matches(st.optString("var"))) bad("write the variable to check (like user)")
            }
            "ai" -> {
                if (!VAR_RE.matches(st.optString("save_as"))) bad("save the reply as: one word, like reply")
                st.put("min_words", maxOf(1, fnum(st.opt("min_words"), 10.0).toInt()))
                if (st.has("ready_text")) {
                    val (r, d) = readyParse(st.optString("ready_text"))
                    st.remove("ready_text"); st.put("ready", r).put("ready_default", d)
                }
                if ((st.optJSONArray("ready")?.length() ?: 0) == 0) st.remove("ready")
                if ((st.optJSONArray("ready_default")?.length() ?: 0) == 0) st.remove("ready_default")
                if (st.has("ready") || st.has("ready_default")) {
                    if (st.optString("ready_mode") !in READY_MODES.keys) st.put("ready_mode", "fallback")
                } else st.remove("ready_mode")
            }
        }
        for (s in listOf("yes", "no")) {
            val a2 = st.optString("on_$s")
            if (a2 == "Open project" && st.optString("${s}_project").isEmpty()) bad("choose the project to open")
            val sp = st.optJSONObject("${s}_set")
            if (sp != null) {
                if (sp.optString("var").isEmpty()) st.remove("${s}_set")
                else if (!VAR_RE.matches(sp.optString("var"))) bad("the variable must be one word, like user")
            }
        }
        return st
    }
}

/** Safe little calculator: numbers, numeric variables, + - * / // % **, ( ),
 *  min max round abs floor ceil rand. */
object Formula {
    private class P(val s: String, val vars: Map<String, Any>?) {
        var i = 0
        fun ws() { while (i < s.length && s[i].isWhitespace()) i++ }
        fun peek(t: String): Boolean { ws(); return s.startsWith(t, i) }
        fun eat(t: String): Boolean { if (peek(t)) { i += t.length; return true }; return false }
        fun expr(): Double {
            var v = term()
            while (true) {
                if (eat("+")) v += term() else if (eat("-")) v -= term() else return v
            }
        }
        fun term(): Double {
            var v = unary()
            while (true) {
                when {
                    peek("**") -> return v
                    eat("//") -> { val d = unary(); if (d == 0.0) throw ArithmeticException("divide by 0"); v = floor(v / d) }
                    eat("*") -> v *= unary()
                    eat("/") -> { val d = unary(); if (d == 0.0) throw ArithmeticException("divide by 0"); v /= d }
                    eat("%") -> { val d = unary(); if (d == 0.0) throw ArithmeticException("divide by 0"); v = ((v % d) + d) % d }
                    else -> return v
                }
            }
        }
        fun unary(): Double {
            if (eat("-")) return -unary()
            if (eat("+")) return unary()
            val b = atom()
            return if (eat("**")) Math.pow(b, unary()) else b
        }
        fun atom(): Double {
            ws()
            if (i >= s.length) throw IllegalArgumentException("formula ends too early")
            if (eat("(")) { val v = expr(); if (!eat(")")) throw IllegalArgumentException("missing )"); return v }
            val c = s[i]
            if (c.isDigit() || c == '.') {
                val st = i
                while (i < s.length && (s[i].isDigit() || s[i] == '.')) i++
                return s.substring(st, i).toDoubleOrNull() ?: throw IllegalArgumentException("bad number")
            }
            if (c.isLetter() || c == '_') {
                val st = i
                while (i < s.length && (s[i].isLetterOrDigit() || s[i] == '_')) i++
                val name = s.substring(st, i)
                if (eat("(")) {
                    val args = mutableListOf<Double>()
                    if (!eat(")")) {
                        do { args += expr() } while (eat(","))
                        if (!eat(")")) throw IllegalArgumentException("missing )")
                    }
                    return call(name, args)
                }
                if (vars == null) return 1.0                        // only checking
                val v = vars[name] ?: throw IllegalArgumentException("“$name” has no number yet (add a Read step that saves it)")
                return (v as? Double) ?: (v as? Number)?.toDouble()
                    ?: throw IllegalArgumentException("“$name” is text, not a number")
            }
            throw IllegalArgumentException("can't read “${s.substring(i)}”")
        }
        fun call(n: String, a: List<Double>): Double = when (n) {
            "min" -> a.minOrNull() ?: 0.0
            "max" -> a.maxOrNull() ?: 0.0
            "abs" -> abs(a[0])
            "floor" -> floor(a[0])
            "ceil" -> ceil(a[0])
            "round" -> if (a.size > 1) { val m = Math.pow(10.0, a[1]); Math.rint(a[0] * m) / m } else Math.rint(a[0])
            "rand" -> {
                val (lo, hi) = if (a.size > 1) minOf(a[0], a[1]).toInt() to maxOf(a[0], a[1]).toInt() else 0 to a[0].toInt()
                Random.nextInt(lo, hi + 1).toDouble()
            }
            else -> throw IllegalArgumentException("unknown function $n")
        }
    }

    fun eval(expr: String, vars: Map<String, Any>): Double {
        val p = P(expr, vars)
        val v = p.expr(); p.ws()
        if (p.i < expr.length) throw IllegalArgumentException("can't read “${expr.substring(p.i)}”")
        return v
    }

    fun check(expr: String) {
        val p = P(expr, null)
        p.expr(); p.ws()
        if (p.i < expr.length) throw IllegalArgumentException("can't read “${expr.substring(p.i)}”")
    }
}
