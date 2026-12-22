"""Local read-only ASGI benchmark. Use the same release for script and EXE."""
import asyncio,json,tempfile,shutil,time,importlib.util
from pathlib import Path
import sys
from PyInstaller.archive.readers import CArchiveReader
async def call(url,body=None):
    resp=[]; finished=asyncio.Event()
    used=False
    async def receive():
        nonlocal used
        if used:await finished.wait();return {'type':'http.disconnect'}
        used=True
        return {'type':'http.request','body':json.dumps(body).encode() if body else b'','more_body':False}
    async def send(event):
        resp.append(event)
        if event['type']=='http.response.body' and not event.get('more_body'):finished.set()
    path,_,qs=url.partition('?')
    t=time.perf_counter()
    await app({'type':'http','asgi':{'version':'3.0'},'http_version':'1.1','method':'POST' if body else 'GET','scheme':'http','path':path,'query_string':qs.encode(),'headers':[(b'host',b'127.0.0.1:8765'),(b'x-api-key',api.API_KEY.encode()),(b'content-type',b'application/json')],'client':('127.0.0.1',1234),'server':('127.0.0.1',8765)},receive,send)
    val=json.loads(b''.join(r.get('body',b'') for r in resp))
    if resp[0]['status']!=200: raise Exception(str(val)[:180])
    if body and ('error' in val or val.get('result',{}).get('isError')):raise ValueError(str(val)[:130])
    return round((time.perf_counter()-t)*1000,1),len(val) if type(val)==list else val.get('id','ok')
def close_worker():
    proc=api._reader
    if proc:
        api._close_reader(proc)
        proc.wait(timeout=12)

async def measure():
    async def group(path, n):
        answers=[await call(path) for _ in range(n)]
        return {"ms":[a[0] for a in answers],"id_or_count":answers[-1][1]}
    print("API", api.__version__,flush=True)
    print("health",await group('/health',7),flush=True)
    print("list",await group('/list',8),flush=True)
    print("status",await group('/status?id=3',3),flush=True)
    print("legacy status",await group('/status?id_or_name=3',3),flush=True)
    await call('/list')
    await asyncio.sleep(.6)   # warm worker, expired snapshot
    print('parallel list',await asyncio.gather(*(call('/list') for _ in range(5))),flush=True)
    close_worker()
    msg={'jsonrpc':'2.0','id':7,'method':'tools/call','params':{'name':'list_scripts','arguments':{}}}
    async def probe():
        t=time.perf_counter();await asyncio.sleep(.05)
        dt=(time.perf_counter()-t)*1000-50
        health=await call('/health')
        return round(dt,1),health
    print('cold MCP + loop lag and health',await asyncio.gather(probe(),call('/mcp',msg)),flush=True)
if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='build') as temp:
        root=Path(temp).resolve()
        path=root/"WindowsBatchScriptManager_api_server.py"
        path.write_bytes(CArchiveReader(sys.argv[1]).extract(path.name))
        # Always measure the API embedded in the supplied release, not today's source.
        sys.path = [p for p in sys.path if Path(p).resolve()!=Path(__file__).resolve().parents[1]]
        spec=importlib.util.spec_from_file_location("bench_server",path)
        api=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        api.API_KEY='test-local-perf-only-123'
        shutil.copyfile(sys.argv[1],api.MAIN_EXE)
        rows=[{'id':i,'name':'fake'+str(i),'path':str(root/('sample'+str(i)+'.py')),'script_type':'python'}
              for i in range(1,21)]
        (root/'WindowsBatchScriptManager_scripts.json').write_text(json.dumps(rows))
        app=api.create_app()
        try:
            asyncio.run(measure())
        finally:
            close_worker()
            if hasattr(api,"_timing_queue"):
                api._timing_queue.join()
