"""Wait for the AgentCore Runtime to finish creating or updating.

create_runtime.py only submits the change; AgentCore rolls the new image out
afterwards. deploy.sh runs this last, so "deployed" means the runtime is
READY, and a rollout that fails stops the deploy with AgentCore's reason
instead of passing unnoticed.

Usage: wait_runtime.py <agentRuntimeArn>
Env:   AWS_REGION, RUNTIME_READY_TIMEOUT (seconds, default 900)
Exit:  0 once READY; 1 when the rollout failed or didn't settle in time.
"""

import os
import sys
import time

import boto3

POLL_SECONDS = 5


def wait(client, runtime_id: str, timeout: float, sleep=time.sleep, clock=time.monotonic) -> tuple[bool, str]:
    """Poll until the runtime is READY (True) or its rollout failed or timed out
    (False), with a line to print either way. Each change of status is printed as it happens."""
    started, last = clock(), None
    while True:
        info = client.get_agent_runtime(agentRuntimeId=runtime_id)
        status = info.get("status") or "UNKNOWN"
        if status != last:
            print(f"runtime status: {status}", flush=True)
            last = status
        if status == "READY":
            return True, f"runtime ready: version {info.get('agentRuntimeVersion')}"
        if status.endswith("FAILED"):
            return False, f"error: the agent runtime is {status}: {info.get('failureReason') or 'AgentCore gave no reason'}"
        if clock() - started >= timeout:
            return False, (f"error: the agent runtime was still {status} after {int(timeout)} seconds. "
                           "It may yet finish: look at it in the AgentCore console, then deploy again.")
        sleep(POLL_SECONDS)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: wait_runtime.py <agentRuntimeArn>", file=sys.stderr)
        return 2
    client = boto3.client("bedrock-agentcore-control", region_name=os.environ["AWS_REGION"])
    ok, message = wait(client, sys.argv[1].rsplit("/", 1)[-1], float(os.environ.get("RUNTIME_READY_TIMEOUT", "900")))
    print(message, flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
