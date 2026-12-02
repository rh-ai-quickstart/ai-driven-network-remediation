"""Enable KServe on the FSC-provisioned OpenShift AI 3 DataScienceCluster."""
import json
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DSC = "/apis/datasciencecluster.opendatahub.io/v2/datascienceclusters/default-dsc"
KSERVE_API = "/apis/serving.kserve.io/v1beta1"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def request(path, patch=None):
    headers = {"Authorization": "Bearer " + (SERVICE_ACCOUNT / "token").read_text().strip()}
    data = None
    if patch is not None:
        headers["Content-Type"] = "application/merge-patch+json"
        data = json.dumps(patch).encode()
    req = Request("https://kubernetes.default.svc" + path, data=data, headers=headers,
                  method="PATCH" if patch is not None else "GET")
    context = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    with urlopen(req, context=context, timeout=10) as response:
        return json.load(response)


def reconcile():
    dsc = request(DSC)
    if dsc["spec"].get("components", {}).get("kserve", {}).get("managementState") != "Managed":
        dsc = request(DSC, {"spec": {"components": {"kserve": {"managementState": "Managed"}}}})
        if dsc["spec"]["components"].get("kserve", {}).get("managementState") != "Managed":
            raise RuntimeError("default-dsc did not accept spec.components.kserve.managementState")
    status = dsc.get("status", {})
    observed = status.get("observedGeneration")
    if observed is not None and observed != dsc["metadata"]["generation"]:
        return "default-dsc is reconciling the updated configuration"
    conditions = {c["type"]: c for c in status.get("conditions", [])}
    kserve = conditions.get("KserveReady", {})
    if kserve.get("status") != "True":
        return f"KserveReady: {kserve.get('message') or kserve.get('reason') or 'pending'}"
    if not any(r["name"] == "inferenceservices" for r in request(KSERVE_API)["resources"]):
        return f"{KSERVE_API} does not serve inferenceservices yet"
    return ""


def main():
    deadline = time.monotonic() + 19 * 60
    previous = None
    while time.monotonic() < deadline:
        try:
            pending = reconcile()
        except HTTPError as error:
            message = f"{error.code} for {error.url}: {error.read().decode(errors='replace')}"
            if error.code not in (404, 409, 429, 500, 502, 503, 504):
                raise SystemExit(message) from error
            pending = message
        except (URLError, TimeoutError) as error:
            pending = str(error)
        if not pending:
            print("KServe is ready and the InferenceService API is served.")
            return
        if pending != previous:
            print(f"Waiting for OpenShift AI: {pending}", flush=True)
            previous = pending
        time.sleep(5)
    raise SystemExit(f"Timed out waiting for OpenShift AI: {previous}")


if __name__ == "__main__":
    main()
