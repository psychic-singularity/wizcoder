from typing import NotRequired, TypedDict


class GraphState(TypedDict):
    task: str
    code: str
    test_code: str
    requirements: str
    execution_logs: str
    is_passed: bool
    iteration: int
    needs_network: bool
    executor_mode: NotRequired[str]
    allow_network: NotRequired[bool]
    allow_dependency_downloads: NotRequired[bool]
    runner_image: NotRequired[str]
    max_iterations: NotRequired[int]
    validation_error: NotRequired[str]
    acceptance_tests: NotRequired[str]
    status: NotRequired[str]
    counts: NotRequired[dict[str, int]]
    artifact_paths: NotRequired[tuple[str, ...]]
    artifacts: NotRequired[dict[str, bytes]]
