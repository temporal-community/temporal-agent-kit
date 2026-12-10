"""The revision of the registry workflow's code and models.

Its own module so the workflow's sandbox imports it passed through: the workflow and the store
read one value, which is also the one a test changes.
"""

REGISTRY_WORKFLOW_REVISION = 2
"""The revision of :class:`~temporal_agent_kit.web.registry_workflow.AgentRegistryWorkflow`'s code
and models."""
