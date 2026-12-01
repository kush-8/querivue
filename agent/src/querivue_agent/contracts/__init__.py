"""Contract definitions."""

# Ensure forward references are resolved
from .actions import SQLAction, SQLActionPlan
from .tools import ExecuteQueryRequest

# Rebuild models to resolve forward references
ExecuteQueryRequest.model_rebuild()
SQLAction.model_rebuild()
SQLActionPlan.model_rebuild()