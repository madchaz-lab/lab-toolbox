# lab/vm/ — KubeVirt provisioning recipe

Provisions the harness VM: fresh Ubuntu root disk via CDI, fresh persistent
home PVC, cloud-init via Secret (userData over 2048 bytes must be a
secretRef — KubeVirt rejects the inline form), SSH via LoadBalancer.

## Files

| File | Role |
|------|------|
| `kurisu-v2-swarm-cloudinit.yaml` | The cloud-init Secret. Creates the user, formats + mounts the home PVC **before** the users module runs, installs opencode + kubectl, writes a blank scaffold config. |
| `kurisu-v2-swarm-vm.yaml` | DataVolume (root), home PVC, VirtualMachine (6 vCPU / 12Gi Guaranteed), SSH LoadBalancer service. |

## Gotchas baked into the cloud-init (learned the hard way)

1. **`ssh_pwauth` is a top-level module key**, not a per-user key. Under
   `users:` it fails schema validation and the user is never created.
2. **`write_files` entries need `defer: true`** — the early module runs
   before `users_groups`, so `owner:` fails with "Unknown user".
3. **The home PVC arrives raw** (`/dev/vdc`): `fs_setup` + `mounts` must
   format and mount it before the users module, or the home silently lands
   on the root disk. Fix-in-place after the fact (mkfs + rsync + UUID fstab)
   works but is messier than getting the order right.
4. Chown the home in `runcmd` too (belt and braces).

## Filling in

Replace every `CHANGE_ME` (namespace, storage class, node, SSH LB IP,
operator public key) with your site's values — validate each with your user
(see [`../../INSTALL.md`](../../INSTALL.md)). Apply order:

```bash
scp kurisu-v2-swarm-cloudinit.yaml kurisu-v2-swarm-vm.yaml admin@CONTROL-PLANE:/tmp/
ssh admin@CONTROL-PLANE "sudo k3s kubectl apply \
  -f /tmp/kurisu-v2-swarm-cloudinit.yaml -f /tmp/kurisu-v2-swarm-vm.yaml"
```

The VM boots blank by design: latest opencode + a minimal scaffold config.
Provider seats and the harness itself are filled in afterwards by
`setup.sh` (see [`../../docs/GETTING-STARTED.md`](../../docs/GETTING-STARTED.md)).
