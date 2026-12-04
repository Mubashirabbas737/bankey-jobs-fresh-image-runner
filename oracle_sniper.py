"""Bankey Jobs OCI A1 fresh-image capacity runner.

Creates a new Ubuntu 24.04 ARM64 instance from an Oracle platform image.
The existing restored Bankey Jobs boot volume is NOT used as the boot source;
it will be attached later as a separate data volume after the new VM is ready.

All account-specific values are supplied through GitHub Actions secrets/variables.
Never commit private keys, OCI config files, or local SSH private keys.
"""

from __future__ import annotations

import os
import re
import sys
import time
from typing import Any

import oci

IN_GITHUB = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"

_REDACT_PATTERNS = [
    (re.compile(r"ocid1\.[A-Za-z0-9._-]+"), "ocid1.***"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "x.x.x.x"),
    (re.compile(r"(?:[0-9a-f]{2}:){15}[0-9a-f]{2}", re.I), "**:**"),
    (re.compile(r"-----BEGIN[\s\S]*?-----END[^-]*-----"), "[private key redacted]"),
    (re.compile(r"https?://\S+"), "[URL redacted]"),
]


def redact(value: Any) -> str:
    text = str(value)
    for pattern, replacement in _REDACT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}] {redact(message)}", flush=True)


def fail(message: str) -> None:
    log(f"FAILED: {message}")
    raise SystemExit(1)


def mask(value: str | None) -> None:
    if IN_GITHUB and value:
        print(f"::add-mask::{value}", flush=True)


def set_github_output(key: str, value: str) -> None:
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")


def env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            fail(f"Missing required setting: {name}")
        return default or ""
    return value


def parse_shapes(raw: str) -> list[tuple[float, float]]:
    shapes: list[tuple[float, float]] = []
    try:
        for entry in raw.split(","):
            if entry.strip():
                cpu, memory = entry.strip().split(":", 1)
                shapes.append((float(cpu), float(memory)))
    except ValueError:
        fail("SHAPE_CONFIGS must use the format 2:12")
    if not shapes:
        fail("SHAPE_CONFIGS is empty")
    return shapes


# OCI authentication: API signing key supplied as a GitHub Actions secret.
TENANCY_OCID = env("OCI_TENANCY_OCID", required=True)
OCI_CONFIG = {
    "user": env("OCI_USER_OCID", required=True),
    "tenancy": TENANCY_OCID,
    "fingerprint": env("OCI_FINGERPRINT", required=True),
    "key_content": env("OCI_PRIVATE_KEY", required=True),
    "region": env("OCI_REGION", "ap-mumbai-1"),
}
key_passphrase = env("OCI_KEY_PASSPHRASE")
if key_passphrase:
    OCI_CONFIG["pass_phrase"] = key_passphrase

COMPARTMENT_OCID = env("OCI_COMPARTMENT_OCID", TENANCY_OCID)
SUBNET_OCID = env("OCI_SUBNET_OCID", required=True)
IMAGE_OCID = env("OCI_IMAGE_OCID")  # leave empty to select latest Ubuntu 24.04 ARM image
AVAILABILITY_DOMAIN = env("OCI_AVAILABILITY_DOMAIN", required=True)
SSH_PUBLIC_KEY = env("SSH_PUBLIC_KEY", required=True)
if "PRIVATE KEY" in SSH_PUBLIC_KEY.upper() or not SSH_PUBLIC_KEY.startswith(("ssh-", "ecdsa-")):
    fail("SSH_PUBLIC_KEY must contain the public .pub key only; never provide the private key")

SHAPE = env("SHAPE", "VM.Standard.A1.Flex")
SHAPE_CONFIGS = parse_shapes(env("SHAPE_CONFIGS", "2:12"))
if SHAPE != "VM.Standard.A1.Flex":
    fail("This Bankey runner is configured only for VM.Standard.A1.Flex")
if SHAPE_CONFIGS != [(2.0, 12.0)]:
    fail("For this migration, SHAPE_CONFIGS must be exactly 2:12")

BOOT_VOLUME_GB = int(env("BOOT_VOLUME_GB", "50"))
if BOOT_VOLUME_GB != 50:
    fail("BOOT_VOLUME_GB must be 50 GB for the current storage plan")

DISPLAY_NAME = env("DISPLAY_NAME", "bankey-jobs-api-free")
OS_NAME = env("OS_NAME", "Canonical Ubuntu")
OS_VERSION = env("OS_VERSION", "24.04")
RETRY_INTERVAL_SECONDS = int(env("RETRY_INTERVAL_SECONDS", "60"))
RUN_MINUTES = int(env("RUN_MINUTES", "10"))
WAIT_RUNNING_SECONDS = int(env("WAIT_RUNNING_SECONDS", "720"))

if RETRY_INTERVAL_SECONDS < 60:
    fail("RETRY_INTERVAL_SECONDS must be at least 60 seconds")
if not 1 <= RUN_MINUTES <= 10:
    fail("RUN_MINUTES must be between 1 and 10")

NO_RETRY = oci.retry.NoneRetryStrategy()


def find_existing_instance(compute: oci.core.ComputeClient):
    instances = oci.pagination.list_call_get_all_results(
        compute.list_instances,
        compartment_id=COMPARTMENT_OCID,
        display_name=DISPLAY_NAME,
    ).data
    for instance in instances:
        if instance.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return instance
    return None


def verify_subnet(network: oci.core.VirtualNetworkClient) -> None:
    subnet = network.get_subnet(SUBNET_OCID).data
    if subnet.lifecycle_state != "AVAILABLE":
        fail(f"Configured subnet is not AVAILABLE (state={subnet.lifecycle_state})")
    if subnet.prohibit_public_ip_on_vnic:
        fail("Configured subnet prohibits public IP assignment")
    log(f"Subnet preflight PASS: state={subnet.lifecycle_state}; public IP permitted")


def pick_image(compute: oci.core.ComputeClient) -> str:
    if IMAGE_OCID:
        image = compute.get_image(IMAGE_OCID).data
        if image.lifecycle_state != "AVAILABLE":
            fail(f"Configured image is not AVAILABLE (state={image.lifecycle_state})")
        log(f"Using explicitly configured image: {image.display_name}")
        return IMAGE_OCID

    images = oci.pagination.list_call_get_all_results(
        compute.list_images,
        compartment_id=COMPARTMENT_OCID,
        operating_system=OS_NAME,
        operating_system_version=OS_VERSION,
        shape=SHAPE,
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    candidates = [
        image for image in images
        if image.lifecycle_state == "AVAILABLE"
        and "minimal" not in (image.display_name or "").lower()
        and "gpu" not in (image.display_name or "").lower()
    ]
    selected = candidates[0] if candidates else None
    if selected is None:
        fail(f"No AVAILABLE {OS_NAME} {OS_VERSION} image found for {SHAPE}; check image access")
    mask(selected.id)
    log(f"Selected platform image: {selected.display_name}; state={selected.lifecycle_state}")
    return selected.id


def is_capacity_error(error: oci.exceptions.ServiceError) -> bool:
    return "capacity" in f"{error.code} {error.message}".lower()


def request_id(error: oci.exceptions.ServiceError) -> str:
    headers = getattr(error, "headers", None) or {}
    return str(headers.get("opc-request-id", "unavailable"))


def wait_until_running(compute: oci.core.ComputeClient, instance_id: str, timeout: int) -> str:
    deadline = time.monotonic() + timeout
    state = "UNKNOWN"
    while time.monotonic() < deadline:
        state = compute.get_instance(instance_id).data.lifecycle_state
        if state in ("RUNNING", "TERMINATED", "TERMINATING"):
            return state
        time.sleep(10)
    return state


def launch_success(compute: oci.core.ComputeClient, instance_id: str, state: str) -> None:
    if state == "RUNNING":
        log("SUCCESS: Bankey Jobs fresh-image instance is RUNNING")
        log("Open OCI Console > Compute > Instances to view its public IP and instance details")
        set_github_output("done", "true")
        return
    if state in ("TERMINATED", "TERMINATING"):
        log(f"Instance reached {state}; workflow remains enabled for the next scheduled check")
        return
    log(f"Instance is still {state}; not marking success and will not create a duplicate")


def run() -> None:
    identity = oci.identity.IdentityClient(OCI_CONFIG)
    compute = oci.core.ComputeClient(OCI_CONFIG)
    network = oci.core.VirtualNetworkClient(OCI_CONFIG)

    log(f"Region {OCI_CONFIG['region']}; shape {SHAPE}; requested size 2 OCPU / 12 GB")
    log(f"Target display name: {DISPLAY_NAME}; fresh Ubuntu image; boot volume {BOOT_VOLUME_GB} GB")

    existing = find_existing_instance(compute)
    if existing:
        log(f"An instance with the target name already exists (state={existing.lifecycle_state})")
        if existing.lifecycle_state == "RUNNING":
            set_github_output("done", "true")
            return
        state = wait_until_running(compute, existing.id, WAIT_RUNNING_SECONDS)
        launch_success(compute, existing.id, state)
        return

    verify_subnet(network)
    image_id = pick_image(compute)
    subnet_id = SUBNET_OCID

    log("Fresh-image launch configuration verified; trying capacity")
    deadline = time.monotonic() + RUN_MINUTES * 60
    attempt = 0

    while time.monotonic() < deadline:
        attempt += 1
        details = oci.core.models.LaunchInstanceDetails(
            compartment_id=COMPARTMENT_OCID,
            availability_domain=AVAILABILITY_DOMAIN,
            display_name=DISPLAY_NAME,
            shape=SHAPE,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                ocpus=2,
                memory_in_gbs=12,
            ),
            source_details=oci.core.models.InstanceSourceViaImageDetails(
                image_id=image_id,
                boot_volume_size_in_gbs=BOOT_VOLUME_GB,
            ),
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=subnet_id,
                assign_public_ip=True,
            ),
            metadata={"ssh_authorized_keys": SSH_PUBLIC_KEY},
        )

        try:
            instance = compute.launch_instance(details, retry_strategy=NO_RETRY).data
        except oci.exceptions.ServiceError as error:
            if is_capacity_error(error):
                log(f"Attempt {attempt}: A1 host capacity unavailable; retrying after {RETRY_INTERVAL_SECONDS}s")
                time.sleep(min(RETRY_INTERVAL_SECONDS, max(0, deadline - time.monotonic())))
                continue
            if error.status == 429:
                log("OCI API rate limit (429); backing off for 180 seconds")
                time.sleep(min(180, max(0, deadline - time.monotonic())))
                continue
            if error.code == "LimitExceeded" or "limit" in (error.message or "").lower():
                fail("OCI service limit/quota rejected the launch; check current tenancy limits and usage")
            fail(
                f"OCI launch request failed: HTTP {error.status} {error.code}: {redact(error.message)}; "
                f"opc-request-id={request_id(error)}"
            )

        mask(instance.id)
        log("OCI accepted the fresh-image launch request; waiting for RUNNING")
        state = wait_until_running(compute, instance.id, WAIT_RUNNING_SECONDS)
        launch_success(compute, instance.id, state)
        return

    log(f"No A1 capacity during this run ({attempt} attempt(s)); the next scheduled run will retry")


def main() -> None:
    try:
        run()
    except oci.exceptions.ServiceError as error:
        fail(
            f"OCI request failed: HTTP {error.status} {error.code}: {redact(error.message)}; "
            f"opc-request-id={request_id(error)}"
        )
    except oci.exceptions.InvalidConfig as error:
        fields = error.args[0] if error.args and isinstance(error.args[0], dict) else {}
        fail(f"Invalid OCI configuration fields: {', '.join(fields) or 'unknown'}")
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 - keep public logs concise and redacted
        fail(f"{type(error).__name__}: {redact(error)}")


if __name__ == "__main__":
    main()
