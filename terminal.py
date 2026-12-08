"""Interactive terminal for repository sessions."""

from langchain_core.messages import HumanMessage

from repo_agent import RepoAgent
from sessions import list_sessions


def compress_history(messages, keep=8):
    if len(messages) <= keep:
        return messages
    omitted = messages[:-keep]
    tasks = [message.content[:240] for message in omitted
             if isinstance(message.content, str) and isinstance(message, HumanMessage)
             and not message.content.startswith(("Tool result (", "Earlier session context:"))]
    prior = [message.content[-800:] for message in omitted
             if isinstance(message.content, str) and message.content.startswith("Earlier session context:")]
    summary = "\n".join([*prior[-1:], *tasks[-5:]])[-1800:]
    return [
        HumanMessage(content=f"Earlier session context:\n{summary}\n"
                     f"{len(omitted)} earlier messages compacted. Inspect the current draft for file state."),
        *messages[-keep:],
    ]


def run_turn(session, task, model, executor, requirements):
    with session.workspace() as workspace:
        agent = RepoAgent(model, workspace, executor, requirements=requirements)
        outcome = agent.run(task, session.messages, verified=session.verified)
        session.save_turn(task, outcome, workspace.patch())
    return outcome


def show_sessions(store):
    for session_id, repo in list_sessions(store):
        print(f"{session_id}  {repo}")


def terminal(session, store, model, executor, requirements, *, read=input):
    print(f"WizCoder session {session.id} · {session.header['repo']}")
    print("/diff /apply /sessions /rewind [turn] /compact /quit")
    while True:
        try:
            command = read(f"[{len(session.turns)}] wizcoder> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not command:
            continue
        verb, _, arg = command.partition(" ")
        try:
            match verb:
                case "/quit":
                    return 0
                case "/sessions":
                    show_sessions(store)
                case "/diff":
                    print(session.patch.decode("utf-8", errors="replace") or "The draft has no edits.")
                case "/apply":
                    print("Applied verified changes." if session.publish() else "No new changes to apply.")
                case "/rewind":
                    turn = int(arg) if arg else max(0, len(session.turns) - 1)
                    session.rewind(turn)
                    print(f"Draft restored to turn {turn}. Use /diff to review it.")
                case "/compact":
                    session.compact(compress_history(session.messages))
                    print("Session context compacted.")
                case _ if verb.startswith("/"):
                    print("Unknown command. Use /diff /apply /sessions /rewind /compact /quit.")
                case _:
                    outcome = run_turn(session, command, model, executor, requirements)
                    print(outcome["reply"])
                    if session.patch:
                        print("Draft tests passed." if outcome["verified"] else "Draft requires verification.")
        except (OSError, ValueError) as exc:
            print(f"Error: {exc}")
