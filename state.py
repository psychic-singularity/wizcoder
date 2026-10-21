from typing import TypedDict


class GraphState(TypedDict):
    task: str              
    code: str              
    test_code: str         
    requirements: str      # pip packages needed by the generated code (one per line)
    execution_logs: str    
    is_passed: bool        
    iteration: int         
    needs_network: bool    # True when the task requires internet access (e.g. web scraping)
