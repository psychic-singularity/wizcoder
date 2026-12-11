"""Interactive terminal for repository sessions."""

from context_budget import ContextBudget
from repo_agent import RepoAgent
from sessions import list_sessions


def run_turn(session, task, model, executor, requirements, *, allow_shell=False, test_command=None, context=None, verification_key=None):
    with session.workspace() as workspace:
        agent = RepoAgent(
            model, workspace, executor, requirements=requirements,
            allow_shell=allow_shell, test_command=test_command, context=context,
        )
        outcome = agent.run(task, session.messages, verified=session.verified_for(verification_key))
        session.save_turn(task, outcome, workspace.patch(), verification_key=verification_key)
    return outcome


def show_sessions(store):
    for session_id, repo in list_sessions(store):
        print(f"{session_id}  {repo}")


def terminal(session, store, model, executor, requirements, *, allow_shell=False, test_command=None, context=None, verification_key=None, ensure_current=None, read=input):
    context = context or ContextBudget.for_model(model)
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
                    if ensure_current:
                        ensure_current()
                    applied = session.publish(verification_key=verification_key)
                    print("Applied verified changes." if applied else "No new changes to apply.")
                case "/rewind":
                    turn = int(arg) if arg else max(0, len(session.turns) - 1)
                    session.rewind(turn)
                    print(f"Draft restored to turn {turn}. Use /diff to review it.")
                case "/compact":
                    session.compact(context.compact(session.messages, force=True))
                    print("Session context compacted.")
                case _ if verb.startswith("/"):
                    print("Unknown command. Use /diff /apply /sessions /rewind /compact /quit.")
                case _:
                    if ensure_current:
                        ensure_current()
                    outcome = run_turn(
                        session, command, model, executor, requirements,
                        allow_shell=allow_shell, test_command=test_command, context=context,
                        verification_key=verification_key,
                    )
                    print(outcome["reply"])
                    if session.patch:
                        print("Draft tests passed." if outcome["verified"] else "Draft requires verification.")
        except (OSError, ValueError) as exc:
            print(f"Error: {exc}")
