"""Stand-in for GemcliHelper: a tiny model of Gemini's mini chat, steered by FAKE_UI (JSON)."""
import json
import os
import sys

ui = {"is_trusted": True, "draft": "", "answer": "## Тест\n* a\n", "opens": True, "models": ["Neon", "Carbon"],
      "garble": False, "finishes": True, "fallback": None, "answer_role": "AXGroup", "vanishes": 0, "answer_identifier": "", "busy": False, "padding": 0, "menu_error": None,
      **json.loads(os.environ.get("FAKE_UI", "{}"))}
s = {"open": False, "temp": False, "text": ui["draft"], "model": "Auto", "menu": False, "sent": "старый вопрос" if ui["busy"] else False, "polls": 0}
log = open(os.environ["FAKE_LOG"], "a")


def nodes():
    if not s["open"]:
        return []
    out = []

    def add(parent, role, description="", **extra):
        out.append({"id": len(out), "parent": parent, "role": role, "description": description, **extra})
        return len(out) - 1

    out.append({"id": 0, "parent": -1})  # real trees contain nodes without a role
    win = add(-1, "AXWindow", title="Gemini Mini Chat — New chat")
    if s["sent"]:
        add(win, "AXButton", "Close mini chat")
        add(win, "AXHeading", s["sent"])
        s["polls"] += 1
        done = ui["finishes"] and s["polls"] > 2
        row = add(win, "AXGroup")
        add(row, ui["answer_role"], ui["answer"] if done else ui["answer"][:3],
            identifier=ui["answer_identifier"])
        if done:
            add(add(row, "AXGroup"), "AXButton", "Copy response")
            if ui["fallback"]:
                s["model"] = ui["fallback"]
        else:
            add(win, "AXButton", "Stop response")
    add(win, "AXTextArea", "Ask questions in a temporary chat" if s["temp"] else "Ask Gemini", value=s["text"])
    add(win, "AXButton", f"{s['model']}, Choose model", identifier="tab_stop_model_selector")
    if s["text"]:
        add(win, "AXButton", "Submit", identifier="send_button")
    if s["menu"]:
        add(win, "AXButton", "Auto, Adapts to your needs")
        for name in ui["models"]:
            add(win, "AXButton", f"Some help, 4 {name}")
    for _ in range(ui["padding"]):
        add(-1, "AXGroup")
    return out


def press(node):
    label = node["description"]
    if "Choose model" in label:
        s["menu"] = True
    elif s["menu"] and (label.startswith("Auto,") or ", 4 " in label):
        s.update(model="Auto" if label.startswith("Auto,") else label.split()[-1], menu=False)
    elif label == "Submit":
        s.update(sent=s["text"], text="")
    elif label == "Close mini chat":
        s["open"] = False


last = []
for line in sys.stdin:
    c = json.loads(line)
    log.write(line)
    log.flush()
    r = {"ok": True}
    if c["cmd"] == "trusted":
        r["trusted"] = ui["is_trusted"]
    elif c["cmd"] == "state":
        r.update(running=True, active=False, hidden=False, front_pid=4242)
    elif c["cmd"] == "tree":
        last = nodes()
        r["nodes"] = last
    elif c["cmd"] == "press":
        press(last[c["id"]])
    elif c["cmd"] == "set_value":
        s["text"] = c["text"] + ("х" if ui["garble"] else "")
    elif c["cmd"] == "activate" and c["pid"] != 1 and ui["vanishes"] and not s["sent"]:
        ui["vanishes"] -= 1
        s["open"] = False
    elif c["cmd"] == "menu":
        if ui["menu_error"]:
            r = {"ok": False, "error": ui["menu_error"]}
        elif c["path"][-1] == "Open Mini Chat":
            s["open"] = ui["opens"]
        elif c["path"][-1] == "New Temporary Chat":
            s.update(temp=True, text="")
    print(json.dumps(r), flush=True)
