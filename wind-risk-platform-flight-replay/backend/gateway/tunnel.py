"""Own a single loopback SSH forward; restarting it never restarts either backend."""
import asyncio
import logging
import os
from pathlib import Path
import subprocess


async def supervise(state):
    host=os.getenv("PLATFORM_SSH_HOST","10.129.59.14")
    key=os.getenv("PLATFORM_SSH_KEY") or next((str(p) for p in
        (Path.home()/".ssh"/n for n in ("pywrf_server_ed25519","gdex_proxy_ed25519")) if p.is_file()),None)
    if not key: raise RuntimeError("缺少已登记的服务器 SSH 密钥")
    bind=int(os.getenv("PLATFORM_FORWARD_PORT","18081"))
    remote=int(os.getenv("PLATFORM_REMOTE_PORT","18081"))
    args=["ssh","-N","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ExitOnForwardFailure=yes",
          "-o","ConnectTimeout=5","-o","ServerAliveInterval=5","-o","ServerAliveCountMax=4","-i",key,
          "-L",f"127.0.0.1:{bind}:127.0.0.1:{remote}","root@"+host]
    process=None
    try:
        while True:
            if (state/"pause-forward").exists():
                if process and process.poll() is None: process.terminate()
                await asyncio.sleep(1)
                continue
            if process is None or process.poll() is not None:
                if process is not None:
                    logging.getLogger("uvicorn.error").warning("Reconnecting SSH forward after exit %s", process.returncode)
                process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                await asyncio.sleep(3)
            else: await asyncio.sleep(1)
    finally:
        if process and process.poll() is None:
            process.terminate()
            await asyncio.to_thread(process.wait)
