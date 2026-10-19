from typing import TypedDict


class GraphState(TypedDict):
    task: str              
    code: str              
    test_code: str         
    execution_logs: str    
    is_passed: bool        
    iteration: int         
