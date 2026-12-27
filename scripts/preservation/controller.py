"""Installed single-run controller. Keep engine access out of the HTTP process."""
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import threading

from .journal import encoded, unique


def receive(pipe):
    return json.loads(pipe.recv_bytes(1024*1024),object_pairs_hook=unique)


def window(pipe, stop, review, dist, identity, writer):
    # Only the private review directory, compiled frontend and a small JSON
    # protocol are supplied. Never inherit Docker configuration or a DB handle.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.chdir(review)
    for key in list(os.environ):
        if key.upper() not in ("SYSTEMROOT","WINDIR","TEMP","TMP"):
            del os.environ[key]
    from .server import serve

    def available():
        pipe.send_bytes(encoded("inventory"))
        return receive(pipe)

    def operate(stage, progress, cancelled):
        pipe.send_bytes(encoded(stage))
        while True:
            message = receive(pipe)
            if "progress" in message:
                progress(message["progress"])
            elif "poll" in message:
                pipe.send_bytes(encoded(bool(stop.is_set() or cancelled())))
            elif "result" in message:
                return message["result"]
            else:
                raise RuntimeError("Unconfirmed action")

    def commands():
        stop.wait()
        yield "stop"

    try:
        sys.stdin = commands()
        serve(review,dist,*identity,writer,operate,available)
    finally:
        pipe.close()


def session(root, base, identity, writer):
    from .engine import Engine, require
    from .workflow import Workflow

    run_id,revision,release=identity
    flow=None
    if writer:
        flow=Workflow(root,revision,release,Engine(run_id,base))
        try:
            flow.precheck()
        except Exception:
            flow.engine=None
            print("Preflight held. Check local tools, engine and capacity. No capture approved.",flush=True)
    ctx=multiprocessing.get_context("spawn")
    host,client=ctx.Pipe()
    stop=ctx.Event()
    child=ctx.Process(target=window,args=(client,stop,root/"review",base/"web",identity,writer))
    issues=[]

    def send(obj):
        host.send_bytes(encoded(obj))

    def cancel():
        send({"poll":True})
        return not host.poll(10) or receive(host) is not False

    def progress(text):
        print("Phase",text,flush=True)
        send({"progress":text})

    def broker():
        try:
            while True:
                item=receive(host)
                if item=="inventory":
                    send(flow.availability() if flow else
                         dict(ready=False,source="Saved rehearsal",destination="Read-only history",
                              pin=release,reason="Archived run. New actions unavailable."))
                    continue
                require(flow and isinstance(item,str) and len(flow.done)<len(flow.steps)
                        and item==flow.steps[len(flow.done)], "Stage not authorized")
                try:
                    result=flow.operate(item,progress,cancel)
                except Exception as exc:
                    print("Hold",item,type(exc).__name__,"• retain this run for reconciliation.",flush=True)
                    if flow.checks and flow.checks[-1]["match"] is False:
                        send({"result":{"checks":flow.checks}})
                    else:
                        send({"failed":True})
                    flow.engine=None
                else:
                    send({"result":result})
        except EOFError:
            return
        except Exception:
            issues.append("Channel lost")
            stop.set()

    print("Run",run_id,flush=True)
    print("Revision",revision,"Release",release,flush=True)
    print("Use the private codes in this window. Enter stop to end the session.",flush=True)
    child.start()
    client.close()
    thread=threading.Thread(target=broker)
    thread.start()
    try:
        for line in sys.stdin:
            if line.strip().lower()=="stop" or not child.is_alive():
                break
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        child.join()
        thread.join()
        host.close()
    require(child.exitcode==0 and not issues,"Interrupted session. Retain for inspection.")
    print("Session closed",flush=True)
