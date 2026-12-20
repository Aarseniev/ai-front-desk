"""Makes a test copy of the workflows: Google Sheets steps become empty steps (a real Google login
cannot be used in public tests), everything else stays as it is."""
import json
import pathlib

root = pathlib.Path(__file__).resolve().parents[2]
out = root / "tests/stack/out"
out.mkdir(exist_ok=True)
VALUES = {"app_url": "http://app:8000", "staff_chat_id": "42"}
CREDS = {"n8n-nodes-base.telegram": {"telegramApi": {"id": "TestTelegram0001", "name": "Test"}},
         "n8n-nodes-base.emailSend": {"smtp": {"id": "TestMail00000001", "name": "Test"}}}
for path in (root / "n8n").glob("*.json"):
    w = json.loads(path.read_text("utf-8"))
    for n in w["nodes"]:
        if n["name"] == "Settings":
            for a in n["parameters"]["assignments"]["assignments"]:
                a["value"] = VALUES.get(a["name"], a["value"])
        if n["type"] == "n8n-nodes-base.googleSheets":
            n.update(type="n8n-nodes-base.noOp", typeVersion=1, parameters={})
        if n["type"] == "n8n-nodes-base.scheduleTrigger":
            n["parameters"]["rule"]["interval"][0]["minutesInterval"] = 1
        if n["type"] in CREDS:
            n["credentials"] = CREDS[n["type"]]
        if n.get("waitBetweenTries"):
            n["waitBetweenTries"] = 500
    (out / path.name).write_text(json.dumps(w), "utf-8")
(out / "creds").write_text(json.dumps([
    {"id": "TestTelegram0001", "name": "Test", "type": "telegramApi",
     "data": {"accessToken": "1:test", "baseUrl": "http://mock"}},
    {"id": "TestMail00000001", "name": "Test", "type": "smtp",
     "data": {"host": "mail", "port": 1025, "secure": False, "disableStartTls": True}}]), "utf-8")
