"""Session counter: a resident program that counts opened sessions.

It subscribes to session.list and counts the "opened" changes, keeps the count in
the plugin's storage, shows it in the terminal status line (surface/update) and
on its page (ui/update), and logs every session.open@1 it observes. The page's
Reset button sends ui/event back here.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "sdk", "python"))
from zerotermux import Plugin  # noqa: E402

COUNT_KEY = "opened"          # storage key, kept across restarts and updates
RESET_COMPONENT = "reset"     # the buttons row on the page

zt = Plugin()
views = set()                 # page instances opened by ui/load and not yet closed
# Events run on the SDK's ordered thread and requests on its pool, so a Reset can
# race a session event; the count is read, changed and stored under this lock.
count_lock = threading.Lock()


def status_text(count, locale):
    if locale.startswith("zh"):
        return "已打开会话：%d" % count
    return "Sessions opened: %d" % count


def publish(host, count, locale):
    """Stores the count and pushes it to the status line and to every open page."""
    host.storage_set(COUNT_KEY, count)
    host.surface_update("terminal.status@1", {"lines": [{"text": status_text(count, locale)}]})
    for view in sorted(views):
        host.ui_update(view, values={"count": str(count)})


@zt.on_event("session.list")
def on_session_list(data):
    if not isinstance(data, dict) or data.get("change") != "opened":
        return
    host = zt.host
    with count_lock:
        publish(host, host.storage_get(COUNT_KEY, 0) + 1, zt.locale)


@zt.intercept("session.open@1", behaviors=["observe"])
def observe_open(args, next, ctx):
    # Observing only: run the rest of the chain unchanged and write down what happened.
    result = next()
    origin = (ctx.params.get("context") or {}).get("origin")
    ctx.host.log("info", "session opened", {"origin": origin})
    return None


@zt.method("ui/load", resident=True)
def page_load(params, ctx):
    views.add(params["view"])
    return {"values": {"count": str(ctx.host.storage_get(COUNT_KEY, 0))}}


@zt.on_notification("ui/closed")
def page_closed(params):
    views.discard(params.get("view"))


@zt.method("ui/event")
def page_event(params, ctx):
    event = params.get("values") or {}
    if event.get("component") == RESET_COMPONENT:
        with count_lock:
            publish(ctx.host, 0, zt.locale)
    return {}


if __name__ == "__main__":
    sys.exit(zt.run())
