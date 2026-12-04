# Bankey Jobs — Fresh Ubuntu A1 Capacity Runner

This repository creates a **new** OCI Ampere A1 instance from a current Oracle Ubuntu 24.04 ARM64 platform image. It does **not** use the old Bankey Jobs boot volume as the new VM's boot source. After the new VM is running, the preserved 18-Nov restored boot volume can be attached separately as a data volume for controlled recovery.

## Fixed Bankey Jobs target

- Region: `ap-mumbai-1`
- Availability Domain: Mumbai AD-1
- Shape: `VM.Standard.A1.Flex`
- Shape configuration: **2 OCPU / 12 GB RAM only**
- New boot volume: **50 GB**
- Destination compartment: `BankeyJobsAutomation`
- Network: existing Bankey public subnet in the Root/Tenancy compartment
- Image: latest available Canonical Ubuntu 24.04 platform image for A1 ARM64, unless `OCI_IMAGE_OCID` is deliberately set
- Display name: `bankey-jobs-api-free`

The runner retries capacity errors for up to 10 minutes per run, with at least 60 seconds between attempts. GitHub Actions schedules another run every 15 minutes. GitHub scheduled starts are best-effort and may be delayed.

## Repository safety

This is a public repository. Never commit OCI private keys, SSH private keys, `.pem` files, local OCI config, or other credentials. Account-specific values belong only in **Settings → Secrets and variables → Actions → Secrets**. The public Actions log redacts OCIDs, IPs, fingerprints and URLs.

## 1. Add GitHub Actions Secrets

Open **Settings → Secrets and variables → Actions → Secrets** and add:

| Secret | Value |
|---|---|
| `OCI_USER_OCID` | `user` value from the verified OCI API-key configuration preview; the `bankey-jobs-github-runner` user |
| `OCI_TENANCY_OCID` | `tenancy` value from OCI API-key configuration preview |
| `OCI_FINGERPRINT` | `fingerprint` value from OCI API-key configuration preview |
| `OCI_PRIVATE_KEY` | Complete contents of the downloaded OCI API signing `.pem`, including BEGIN/END lines |
| `OCI_COMPARTMENT_OCID` | OCID of `BankeyJobsAutomation` |
| `OCI_SUBNET_OCID` | OCID of the existing `public subnet-bankey-vcn` in Root/Tenancy |
| `OCI_AVAILABILITY_DOMAIN` | `rTEv:AP-MUMBAI-1-AD-1` |
| `SSH_PUBLIC_KEY` | Full one-line contents of the new SSH `.pub` file |

Optional secrets:

- `OCI_KEY_PASSPHRASE`: only if the OCI API signing key is encrypted with a passphrase.
- `OCI_IMAGE_OCID`: normally leave unset so the script selects the latest available Ubuntu 24.04 A1 platform image.

Do not add SMTP secrets for the initial deployment. Email notifications are not required; after success, inspect the VM in the OCI Console.

## 2. Generate a separate SSH key on Windows

Open **Windows PowerShell** (not GitHub and not OCI Cloud Shell) and run:

```powershell
ssh-keygen -t rsa -b 4096 -f "$env:USERPROFILE\.ssh\bankey-jobs-oci"
```

When prompted, choose a passphrase and keep it safe, or leave it empty if you understand the local private-key risk. The command creates:

- `bankey-jobs-oci` — **private key**. Keep it only on your PC. Never upload or commit it.
- `bankey-jobs-oci.pub` — public key. This is the only file whose contents go into GitHub secret `SSH_PUBLIC_KEY`.

To display the public key for copying:

```powershell
Get-Content "$env:USERPROFILE\.ssh\bankey-jobs-oci.pub"
```

## 3. Add GitHub Actions Variables

Open **Settings → Secrets and variables → Actions → Variables** and add:

| Variable | Value |
|---|---|
| `OCI_REGION` | `ap-mumbai-1` |
| `SHAPE` | `VM.Standard.A1.Flex` |
| `SHAPE_CONFIGS` | `2:12` |
| `BOOT_VOLUME_GB` | `50` |
| `DISPLAY_NAME` | `bankey-jobs-api-free` |
| `RUN_MINUTES` | `10` |
| `RETRY_INTERVAL_SECONDS` | `60` |
| `WAIT_RUNNING_SECONDS` | `720` |

The script rejects a different shape configuration or boot volume size to protect the agreed Bankey Jobs migration limits.

## 4. IAM permissions

The existing `BankeyJobsLauncherPolicy` should be reviewed before enabling the workflow. The runner needs permission to create/manage instances in `BankeyJobsAutomation`, use the Root/Tenancy subnet and volume resources, and inspect/read Oracle platform images. Do not grant `manage all-resources` or add the automation user to Administrators.

## 5. Enable and run only after setup

1. Verify all required Secrets and Variables have been saved.
2. Open **Actions** and enable workflows if GitHub asks.
3. Open **Bankey Jobs Fresh Image A1 Retry**.
4. Run one manual workflow as the first test.
5. Confirm the logs select a Canonical Ubuntu 24.04 ARM64 image and request exactly 2 OCPU / 12 GB with a 50 GB boot volume.
6. If the result is `Out of host capacity`, the next scheduled run retries. Do not interpret that as a code or IAM error.
7. When the VM reaches `RUNNING`, the workflow disables itself. Find the public IP in OCI Console → Compute → Instances.

The workflow uses a public GitHub repository, so all Actions logs are public. Review logs before sharing them and never print secrets or private keys.

## 6. After the VM is RUNNING

Do not delete or detach any preserved Bankey boot volumes or backups. First verify the new VM, then attach the 18-Nov restored boot volume as a secondary data volume and inspect it safely before copying application data/configuration. Keep the original volume and backups until the recovered backend, HTTPS, Clerk, MongoDB, Firebase notifications and Flutter app have all been tested.

## Resource budget

Current known preserved boot volumes: 3 × 47 GB = 141 GB. New boot volume: 50 GB. Estimated combined volume allocation after the new VM: **191 GB of the 200 GB Always Free block-volume allowance**, leaving approximately 9 GB, assuming there are no other boot/block volumes consuming storage. Always check OCI Block Storage usage before creating any additional volumes.
