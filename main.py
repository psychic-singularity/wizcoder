"""WizCoder CLI — self-correcting AI coding agent."""
import sys
from agent import build_graph

# Ensure UTF-8 output encoding on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    task = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else input("Enter your coding task: ")
    if not task.strip():
        print("No task provided.")
        sys.exit(1)

    print(f"\n[TASK] {task}")
    app = build_graph()
    try:
        result = app.invoke({
            "task": task,
            "code": "",
            "test_code": "",
            "requirements": "",
            "execution_logs": "",
            "is_passed": False,
            "iteration": 0,
            "needs_network": False,
        })
    except Exception as e:
        print(f"\n[ERROR] {e}")
        sys.exit(1)

    print("\n" + "=" * 65)
    if result["is_passed"]:
        print(f"🎉 [SUCCESS] Solution verified and tests passed on iteration {result['iteration']}!")
    else:
        print(f"⚠️ [FINISHED] Completed {result['iteration']} iteration(s). Tests did not fully pass.")
    print("=" * 65)

    with open("output.py", "w", encoding="utf-8") as f:
        f.write(result["code"])
    print(f"\n[SAVED] Final code written to output.py\n")


if __name__ == "__main__":
    main()
