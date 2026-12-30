"""Let AIKB end when its window closes."""
import threading


def let_go(window):
    """Stop waiting for the page once the window has closed.

    pywebview hands the result of a button's action to the page and waits until the page has taken it. A page
    that closed meanwhile never does, and AIKB would stay open without a window. Only that wait ends early:
    the action itself is done by then.
    """
    closed = getattr(getattr(window, "events", None), "closed", None)
    if not hasattr(closed, "is_set"):
        return
    ask = window.evaluate_js

    def evaluate_js(*args, **kwargs):
        done, answer = threading.Event(), {}

        def run():
            try:
                answer["value"] = ask(*args, **kwargs)
            except BaseException as exc:
                answer["error"] = exc
            finally:
                done.set()

        if closed.is_set():
            return None
        threading.Thread(target=run, name="aikb-page", daemon=True).start()
        while not done.wait(0.2):
            if closed.is_set():
                return None
        if "error" in answer:
            raise answer["error"]
        return answer["value"]

    window.evaluate_js = evaluate_js
