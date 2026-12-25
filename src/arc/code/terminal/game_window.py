"""Standalone desktop window for the ARC Code waiting mini-game.

The parent terminal process communicates with this window through JSON-lines on
stdin/stdout. The child never owns or blocks the agent worker.
"""
from __future__ import annotations

import json
import queue
import random
import sys
import threading
from typing import Any


def make_question(rng: Any = None) -> dict[str, Any]:
    """Create a small non-negative arithmetic question."""
    chooser = rng or random
    operation = chooser.choice(("+", "-", "×"))
    if operation == "+":
        left, right = chooser.randint(12, 89), chooser.randint(4, 58)
        answer = left + right
    elif operation == "-":
        left = chooser.randint(25, 99)
        right = chooser.randint(2, min(24, left))
        answer = left - right
    else:
        left, right = chooser.randint(2, 12), chooser.randint(2, 9)
        answer = left * right
    return {"left": left, "right": right, "operation": operation, "answer": answer}


def make_hint(question: dict[str, Any]) -> str:
    """Return a short strategy hint without revealing the answer."""
    operation = str(question.get("operation") or "")
    right = int(question.get("right") or 0)
    if operation == "+":
        return f"Split {right} into tens and ones, then add each part."
    if operation == "-":
        return "Subtract the tens first, then subtract the remaining ones."
    return f"Break {right} into smaller factors and use the distributive property."


def _send_event(event: dict[str, Any], lock: threading.Lock) -> None:
    with lock:
        sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
    except Exception as exc:
        _send_event({
            "type": "error",
            "message": f"Could not initialize the desktop GUI ({type(exc).__name__}: {exc})",
        }, threading.Lock())
        return 1

    output_lock = threading.Lock()
    incoming: queue.Queue[dict[str, Any]] = queue.Queue()
    state: dict[str, Any] = {
        "active": False, "paused": False, "agent_active": False,
        "score": 0, "question": None, "answer_pending": False,
    }

    def send(event_type: str, **values: Any) -> None:
        _send_event({"type": event_type, **values}, output_lock)

    def read_parent() -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(message, dict):
                incoming.put(message)

    threading.Thread(target=read_parent, daemon=True, name="arc-game-ipc").start()

    background, panel = "#101827", "#172338"
    foreground, muted = "#edf3fb", "#9cacc1"
    accent, warning, success = "#77c8ff", "#f7c66a", "#8ee2aa"

    root.title("ARC Code · Waiting Game")
    root.configure(background=background)
    root.geometry("440x350")
    root.minsize(400, 320)
    try:
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Arc.TEntry", fieldbackground="#0c1422", foreground=foreground,
                        insertcolor=foreground, padding=8)
        style.configure("Arc.TButton", background="#263852", foreground=foreground,
                        padding=(12, 7), borderwidth=0)
        style.map("Arc.TButton", background=[("active", "#355273"), ("disabled", "#202b3b")],
                  foreground=[("disabled", muted)])
    except Exception:
        pass

    frame = tk.Frame(root, bg=background, padx=24, pady=20)
    frame.pack(fill="both", expand=True)
    tk.Label(frame, text="A SMALL BREAK", bg=background, fg=accent,
             font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
    tk.Label(frame, text="Mental-math challenge", bg=background, fg=foreground,
             font=("TkDefaultFont", 19, "bold")).pack(anchor="w", pady=(3, 10))

    status = tk.StringVar(value="ARC is still working. Start a quick game or choose Later.")
    tk.Label(frame, textvariable=status, bg=panel, fg=warning, justify="left",
             anchor="w", wraplength=370, padx=12, pady=10,
             font=("TkDefaultFont", 10)).pack(fill="x", pady=(0, 14))
    question_label = tk.Label(frame, text="Ready when you are.", bg=background,
                              fg=foreground, font=("TkDefaultFont", 25, "bold"))
    question_label.pack(pady=(4, 12))

    answer_var = tk.StringVar()
    answer_entry = ttk.Entry(frame, textvariable=answer_var, style="Arc.TEntry", justify="center")
    answer_entry.pack(fill="x")
    answer_entry.configure(state="disabled")
    hint_label = tk.Label(frame, text="", bg=background, fg=muted, wraplength=370,
                          justify="left", anchor="w", font=("TkDefaultFont", 9))
    hint_label.pack(fill="x", pady=(8, 2))
    buttons = tk.Frame(frame, bg=background)
    buttons.pack(fill="x", pady=(14, 0))

    def set_active_controls(enabled: bool) -> None:
        answer_entry.configure(state="normal" if enabled else "disabled")
        check_button.configure(state="normal" if enabled else "disabled")
        hint_button.configure(state="normal" if enabled else "disabled")

    def show_question() -> None:
        question = make_question()
        state["question"] = question
        state["answer_pending"] = False
        question_label.configure(
            text=f'{question["left"]}  {question["operation"]}  {question["right"]}  =  ?'
        )
        answer_var.set("")
        hint_label.configure(text="")
        set_active_controls(not state["paused"])
        if not state["paused"]:
            answer_entry.focus_set()

    def play() -> None:
        state["active"] = True
        state["score"] = 0
        state["paused"] = bool(state["agent_active"])
        score_label.configure(text="Score  0")
        play_button.pack_forget()
        later_button.pack_forget()
        pause_button.pack(side="left", padx=(0, 8))
        hint_button.pack(side="left", padx=(0, 8))
        check_button.pack(side="right")
        show_question()
        if state["paused"]:
            status.set("ARC is active again — the game is paused. Resume when you are ready.")
            pause_button.configure(text="Resume")
        else:
            status.set("Enter your answer. The agent continues independently.")
        send("started")
        if state["paused"]:
            send("paused")

    def check_answer(event: Any = None) -> None:
        if not state["active"] or state["paused"] or state["answer_pending"]:
            return
        try:
            guess = int(answer_var.get().strip())
        except ValueError:
            status.set("Enter a whole number.")
            return
        question = state["question"]
        if not isinstance(question, dict):
            return
        correct = guess == question["answer"]
        if correct:
            state["score"] += 1
            status.set("Correct. Next question…")
        else:
            status.set(f'Not quite — the answer was {question["answer"]}. Next question…')
        state["answer_pending"] = True
        score_label.configure(text=f'Score  {state["score"]}')
        send("answer", correct=correct, score=state["score"])
        root.after(650, show_question)

    def toggle_pause() -> None:
        if not state["active"]:
            return
        state["paused"] = not state["paused"]
        if state["paused"]:
            status.set("Game paused. ARC continues working independently.")
            pause_button.configure(text="Resume")
            set_active_controls(False)
            send("paused")
        else:
            status.set("ARC is active — you can continue alongside it."
                        if state["agent_active"] else "Game resumed.")
            pause_button.configure(text="Pause")
            set_active_controls(True)
            answer_entry.focus_set()
            send("resumed")

    def show_hint() -> None:
        question = state["question"]
        if isinstance(question, dict):
            hint_label.configure(text="Hint · " + make_hint(question))

    def later() -> None:
        send("dismissed")
        root.destroy()

    play_button = ttk.Button(buttons, text="Play", style="Arc.TButton", command=play)
    play_button.pack(side="left", padx=(0, 8))
    later_button = ttk.Button(buttons, text="Later", style="Arc.TButton", command=later)
    later_button.pack(side="left")
    pause_button = ttk.Button(buttons, text="Pause", style="Arc.TButton", command=toggle_pause)
    hint_button = ttk.Button(buttons, text="Hint", style="Arc.TButton", command=show_hint)
    check_button = ttk.Button(buttons, text="Check", style="Arc.TButton", command=check_answer)
    score_label = tk.Label(buttons, text="Score  0", bg=background, fg=success,
                           font=("TkDefaultFont", 10, "bold"))
    score_label.pack(side="right")
    answer_entry.bind("<Return>", check_answer)

    def apply_parent_message(message: dict[str, Any]) -> bool:
        kind = str(message.get("type") or "")
        if kind == "shutdown":
            root.destroy()
            return False
        if kind == "agent_started":
            state["agent_active"] = False
            status.set("ARC is working. You can play while the agent runs.")
        elif kind == "agent_activity":
            state["agent_active"] = True
            if state["active"] and not state["paused"]:
                state["paused"] = True
                pause_button.configure(text="Resume")
                set_active_controls(False)
                status.set("ARC resumed — game paused. Resume when you are ready.")
                send("paused")
            else:
                status.set("ARC resumed working. You can still start or resume the game.")
        elif kind == "agent_done":
            state["agent_active"] = False
            status.set("ARC finished this task. Continue playing or close this window.")
        return True

    def poll_parent() -> None:
        keep_polling = True
        while True:
            try:
                message = incoming.get_nowait()
            except queue.Empty:
                break
            keep_polling = apply_parent_message(message) and keep_polling
        if keep_polling:
            try:
                if root.winfo_exists():
                    root.after(100, poll_parent)
            except tk.TclError:
                pass

    def on_close() -> None:
        send("closed")
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(100, poll_parent)
    root.lift()
    root.focus_force()
    _send_event({"type": "ready"}, output_lock)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
