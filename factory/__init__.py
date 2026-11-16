"""The software factory: many AWS Startup Factory sandboxes working a shared backlog.

This package is shared by three things, so it only depends on boto3 and the
standard library:
    - the orchestration Lambdas (factory/handlers.py)
    - the sandbox image (agent/factory_run.py)
    - the local CLI (cli/factory.py)

See docs/factory.md for how the pieces fit together.
"""
