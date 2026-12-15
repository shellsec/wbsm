"""Local-only packaged integration. No pre-existing services, tasks or secrets used."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ai_operations
import main
import ops_fleet as fleet
import ops_store as data
from runtime_checks import check_started


def mcp(node,method,**args):
    res=fleet.request(node,"/mcp",{"jsonrpc":"2.0","id":1,"method":"tools/call",
                                    "params":{"name":method,"arguments":args}})
    assert not res["result"].get("isError"),res
    return json.loads(res["result"]["content"][0]["text"])


def denied(node,path,body=None,status="403"):
    try:
        fleet.request(node,path,body)
    except ValueError as exc:
        assert status in str(exc),exc
    else:
        raise AssertionError("Expected denial: "+path)


def smoke(root,exe,stack):
    workers=[]
    for i in range(2):
        name=f"local-{i}"
        folder=root/name
        folder.mkdir()
        api=folder/main.API_SERVER_SCRIPT_NAME
        shutil.copy2(exe,folder/"wbsm.exe")
        shutil.copy2(Path(main.__file__).parent/api.name,api)
        script=folder/"deploy.py"
        (folder/"release.txt").write_text("deployment-"+name)
        script.write_text("import os,pathlib,shutil\nshutil.copyfile('release.txt','installed.txt')\nprint('deployment smoke')\n(pathlib.Path(os.environ['WBSM_ARTIFACT_DIR'])/'report.txt').write_text('test')\n")
        cfg=folder/main.SCRIPT_LIST_CONFIG_FILENAME
        cfg.write_text(json.dumps([{"id":1,"name":name,"script_type":"python","path":str(script),
                                    "work_dir":str(folder),"interpreter":sys.executable,"log_output":True}]))
        keyname=f"LOCAL_WBSM_{i}"
        os.environ[keyname]=data.issue(folder,"bot","request",[1],1)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        fleet.save_node(root,name,f"http://127.0.0.1:{port}",keyname,"local",1)
        process=subprocess.Popen([sys.executable,str(api),"--host","127.0.0.1","--port",str(port)],
                                  cwd=folder,env=dict(os.environ,API_KEY=secrets.token_hex()),
                                  stdout=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        stack.callback(process.wait,timeout=8)
        stack.callback(process.terminate)
        assert check_started(main,process,port)
        workers.append(folder)
    nodes=data.rows(root,"SELECT * FROM nodes ORDER BY name")
    key=os.environ.pop("LOCAL_WBSM_1")
    batch=fleet.dispatch(root,nodes,"inspect")
    assert {r["state"] for r in data.rows(root,"SELECT state FROM jobs WHERE batch=?",(batch,))}=={"verified","error"}
    os.environ["LOCAL_WBSM_1"]=key
    fleet.dispatch(root,[nodes[1]],"inspect",batch)
    assert all(r["state"]=="verified" for r in data.rows(root,"SELECT state FROM jobs WHERE batch=?",(batch,)))
    print("Two nodes: inspect and partial retry OK",flush=True)
    node=nodes[0]
    denied(node,"/start?id=1",{})
    denied(node,"/task-operations",dict(action="start",task_id=2,request_key="wrong"))
    denied(node,"/program/update",{})
    denied_tool=fleet.request(node,"/mcp",{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"start_script","arguments":{"id":1}}})
    assert denied_tool["result"]["isError"]
    batch=fleet.dispatch(root,nodes,"deploy")
    jobs=data.rows(root,"SELECT * FROM jobs WHERE batch=? ORDER BY name",(batch,))
    assert all(j["state"]=="pending_approval" for j in jobs),jobs
    for folder,job in zip(workers,jobs):
        ident=json.loads(job["detail"])["operationId"]
        with patch.object(main,"CONFIG_PATH",folder/main.SCRIPT_LIST_CONFIG_FILENAME):
            item=main.load_cli_task_items()[0]
            state=ai_operations.transition_operation(folder/"ai_operations.sqlite3",ident,actor="desktop:local",
                                                      event="approve",parameters=item)
            assert state=="approved"
        subprocess.run([str(folder/"wbsm.exe"),"--execute-approved-task-operation",ident],check=True,cwd=folder,timeout=45)
    fleet.dispatch(root,nodes,"deploy",batch)
    jobs=data.rows(root,"SELECT * FROM jobs WHERE batch=? ORDER BY name",(batch,))
    assert all(j["state"]=="succeeded" for j in jobs),jobs
    assert all((folder/"installed.txt").read_text()=="deployment-"+folder.name for folder in workers)
    print("Independent keys, denied actions, two approved packaged deployment runs and tracking OK",flush=True)
    run=json.loads(jobs[0]["detail"])["runId"]
    folder=workers[0]
    receiver=data.issue(folder,"second","request",[1],1)
    actor="api:"+hashlib.sha256(receiver.encode()).hexdigest()
    os.environ["SECOND_TEST_KEY"]=receiver
    other=dict(node,credential="SECOND_TEST_KEY")
    sent=mcp(node,"update_handoff",action="send",recipient=actor,note="Review report",run_id=run)
    assert fleet.request(other,"/handoffs")[0]["id"]==sent["id"]
    assert mcp(other,"update_handoff",action="claim",id=sent["id"])["state"]=="claimed"
    assert fleet.request(other,"/handoffs",dict(action="done",id=sent["id"]))["state"]=="done"
    assert mcp(node,"list_handoffs")[0]["state"]=="done"
    assert mcp(node,"diagnose_run",run_id=run)==fleet.request(node,"/task-runs/"+run+"/diagnosis")
    denied(other,"/task-runs/"+run,status="404")
    data.revoke(folder,actor)
    denied(other,"/capabilities",status="401")
    assert len(data.rows(folder,"SELECT * FROM key_events"))>=8
    print("HTTP and MCP handoff, diagnostics, actor isolation, audit and revocation OK",flush=True)


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
        smoke(Path(root),Path(sys.argv[1]).resolve(),stack)
