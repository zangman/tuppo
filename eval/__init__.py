"""Tool-calling eval suite for tuppo.

Runs the app's real tool dispatch (core_brain.execute_tool) against a
hermetic sandbox and scores tool selection, argument accuracy and multi-hop
data flow for an OpenAI-compatible LLM endpoint.
"""
