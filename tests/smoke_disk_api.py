"""Exercise the ASGI app in process and the real, read-only WBSM CLI."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import WindowsBatchScriptManager_api_server as api
import ops_store


async def request(app, key, path, body=None):
    sent=[]
    done=asyncio.Event()
    received=False
    async def receive():
        nonlocal received
        if received:
            await done.wait()
            return {"type":"http.disconnect"}
        received=True
        return {"type":"http.request","body":json.dumps(body).encode() if body else b""}
    async def send(event):
        sent.append(event)
        if event["type"]=="http.response.body" and not event.get("more_body"):
            done.set()
    await app({"type":"http","asgi":{"version":"3.0"},"http_version":"1.1",
               "method":"POST" if body else "GET","scheme":"http","path":path,"query_string":b"",
               "headers":[(b"x-api-key",key.encode()),(b"content-type",b"application/json")],
               "client":("127.0.0.1",10000),"server":("127.0.0.1",80)},receive,send)
    return sent[0]["status"],json.loads(b"".join(r.get("body",b"") for r in sent))


async def check(folder):
    cli=api.get_cli_cmd()
    with patch.object(api,"ROOT",folder),patch.object(api,"get_cli_cmd",return_value=cli),patch.object(api,"DISABLE_AUTH",False),patch.object(api,"API_KEY","test-custom-primary"):
        app=api.create_app()
        token=ops_store.issue(folder,"test","disk",[],1)
        read=ops_store.issue(folder,"reader","read",[],1)
        for key,expected in [("",401),(read,403),(token,200)]:
            code,data=await request(app,key,"/disk/status")
            assert code==expected,(code,data)
        assert data["drives"]
        code,data=await request(app,token,"/disk/cleanup",{"path":"C:"})
        assert code==400,code
        result,error=api.execute_mcp_tool("get_disk_status",{})
        assert not error and json.loads(result)["drives"],result
        print("HTTP 401/403/200, invalid cleanup 400, MCP -> CLI -> drives OK")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(check(Path(tmp)))
