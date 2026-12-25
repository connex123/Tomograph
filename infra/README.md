# Single-host Virtax lab

Use this only for an isolated, disposable development cluster. The CloudFormation template creates one m7i.xlarge, a dedicated VPC with internet egress, a public IPv4 address, an inbound-closed security group and a minimal Systems Manager channel role. It requires IMDSv2. The encrypted 100 GiB gp3 root volume survives stop and is deleted on termination. No guest ports, public API, peering or SSH ingress are needed.

## Provision and verify

1. Check for an existing Tomograph stack before creating one. Select an official Canonical Ubuntu 26.04 amd64 server image (owner 099720109477, root /dev/sda1) in the target region and a zone offering nested virtualization on m7i.xlarge. Check the regional standard vCPU quota and available credits. Use a dedicated deployment role.
2. Validate `host.json` in CloudFormation. Create the stack with the selected ImageId and Zone parameters, CAPABILITY_IAM and Project=Tomograph. Wait for CREATE_COMPLETE. Target only the HostId output. Verify the instance belongs to this stack and is online in Systems Manager.
3. From Run Command check `systemctl list-timers tomograph-stop.timer` immediately. If missing, stop the instance and investigate cloud-init. A systemd timer requests shutdown 60 minutes after each boot, even during active tests. It depends on a functioning OS and is no billing guarantee. Stop explicitly after use and verify the EC2 state.
4. Run `python3 host-check.py` on the host. Exit 2 indicates blockers. Install dkms, build-essential and linux-headers-$(uname -r) as needed and rerun. The probe creates and closes an empty KVM VM, without guest code. Optional signals describe the caller's view only. Run `python3 infra/test_host.py` from the repository root for offline tests.
5. Follow the [single-node installer](https://docs.virtax.dev/) with the adapter's pinned release 0.1.15. Keep the installer, logs and .virtax-state in a root-only directory. Use a temporary SSH identity restricted to loopback with the local host key pinned and verify passwordless sudo. Remove the identity and authorization when done. Use the route's private source IP for at, both /32 ranges and ingress addresses, and its device for outside. Keep the optional public endpoints disabled. Reserve 64 GiB for the file pool plus build and OS headroom. Check the dry run, then run up and verify the worker, storage and node list. Never print the operator key or put it in command text.
6. After a restart check the timer, kernel headers, KVM, module, services and node health again. No inbound EC2 rule protects the host from a guest. Keep guests without NICs and run trusted probes only. See the [qualification contract](../docs/implementation/platform.md) before attempting live branching.

## Cost and retirement

At illustrative us-east-1 rates, allow $0.2016 per running hour plus $0.005 for IPv4 and $8 per month for the disk even while stopped, before credits and other usage. Check pricing and billing separately. When the lab is retired, preserve any required evidence privately and delete only its dedicated stack after confirming the host and disk can be discarded.
