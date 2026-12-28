"""Open the classic step window for every step type and check that the
whole form and the OK / Cancel buttons are built (no error half-way)."""
import os
import sys
import tkinter as tk
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import KeyPresser as kp  # noqa: E402

root = tk.Tk()
root.withdraw()
fails = 0
for t in kp.STEP_TYPES:
    st = {"type": t, "name": f"test {t}"}
    if t == "group":
        st["steps"] = [{"type": "key", "key": "j"}]
        st["chance"] = 50
    if t == "ai":
        st.update(ready=[{"words": "invoice | bill", "replies": ["Thanks"]}],
                  ready_default=["Thank you"], ready_mode="first")
    if t == "if":
        st.update(op=kp.IF_CHANCE, value="30")
    try:
        d = kp.StepDialog(root, st, ["Main", "Other"])
        d.update_idletasks()
        n_ok = len(d.foot.winfo_children())
        ok = n_ok >= 2
        print(("✔ " if ok else "FAIL: ") + f"{t}: step window built, "
              f"{n_ok} buttons at the bottom", flush=True)
        fails += 0 if ok else 1
        d.destroy()
    except Exception:
        fails += 1
        print(f"FAIL: {t}: the step window broke while building:")
        traceback.print_exc()
root.destroy()
if fails:
    sys.exit(f"{fails} step windows are broken")
print("STEP WINDOW TEST PASSED")
