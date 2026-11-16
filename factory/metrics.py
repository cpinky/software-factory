"""CloudWatch metrics for the factory dashboard and alarms. Best effort: a
metric that fails to publish must never fail the work it describes."""

import boto3

from . import config

_client = None


def emit(name: str, value: float = 1, unit: str = "Count", project: str | None = None) -> None:
    global _client
    try:
        if _client is None:
            _client = boto3.client("cloudwatch", region_name=config.REGION)
        data = [{"MetricName": name, "Value": value, "Unit": unit}]
        if project:
            data.append({**data[0], "Dimensions": [{"Name": "Project", "Value": project}]})
        _client.put_metric_data(Namespace=config.METRIC_NAMESPACE, MetricData=data)
    except Exception as exc:  # noqa: BLE001
        print(f"metric {name} not published: {exc}")
