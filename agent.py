import os
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field

from state import GraphState

load_dotenv()


class CodeGenerationOutput(BaseModel):
    """Pydantic schema enforcing structured code and unit test output from the LLM."""
    reasoning: str = Field(description="Step-by-step explanation of the solution or bug fix.")
    code: str = Field(description="Complete, valid Python implementation code.")
    test_code: str = Field(description="Complete pytest assertion functions testing the implementation.")


def get_llm():
    """Initializes the Gemini model using API key from environment."""
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or .env file.")

    # Defaults to fast, low-latency model with fallback
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    return ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=api_key,
        temperature=0.1,
    )


def generate_or_fix_code(state: GraphState) -> dict:
    """
    Node 1: Generates initial code + tests, or analyzes execution_logs to fix errors.

    Args:
        state: The current GraphState containing task, iteration, and logs.

    Returns:
        Dict with updated 'code' and 'test_code'.
    """
    task = state["task"]
    iteration = state.get("iteration", 0)
    current_code = state.get("code", "")
    current_tests = state.get("test_code", "")
    execution_logs = state.get("execution_logs", "")

    llm = get_llm()
    structured_llm = llm.with_structured_output(CodeGenerationOutput)

    if iteration == 0:
        # First iteration: Initial generation from user requirement
        system_prompt = (
            "You are an expert Python developer and test engineer. "
            "Write a clean, self-contained Python solution and comprehensive pytest test functions "
            "for the requested task. Do not include markdown code block syntax inside the json values."
        )
        user_prompt = f"Task: {task}"
    else:
        # Subsequent iterations: Debug and fix based on pytest error logs
        system_prompt = (
            "You are an expert Python debugging engineer. "
            "The previous code or tests failed with errors during execution. "
            "Analyze the failure logs, identify the root cause, and produce fixed implementation code "
            "and/or corrected pytest assertions."
        )
        user_prompt = (
            f"Original Task: {task}\n\n"
            f"--- Current Code ---\n{current_code}\n\n"
            f"--- Current Tests ---\n{current_tests}\n\n"
            f"--- Pytest Execution Logs & Failure Traceback ---\n{execution_logs}\n\n"
            "Please fix the code or tests so that all pytest assertions pass cleanly."
        )

    response: CodeGenerationOutput = structured_llm.invoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt),
    ])

    return {
        "code": response.code,
        "test_code": response.test_code,
    }
