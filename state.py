from typing import TypedDict


class GraphState(TypedDict):
    """Represents the shared state of the coding agent in LangGraph."""
    task: str              # User requirement / problem description
    code: str              # Generated Python implementation code
    test_code: str         # Generated pytest assertion code
    execution_logs: str    # Output / stdout / stderr from test runner
    is_passed: bool        # Status flag indicating if tests passed
    iteration: int         # Loop counter tracking executions (max = 3)
