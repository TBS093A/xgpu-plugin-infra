# Provisioning templates

The infrastructure this plugin creates is defined here, in the plugin's own repository, and shipped
inside both images (the plugin reads the catalog; the runner executes it). A run pins the digest of
this whole directory: a plan made from one build is never applied with another.

```
templates/
  terraform/<id>/       one stack per template: template.json + *.tf + .terraform.lock.hcl
  terraform/modules/    modules shared by the stacks
  ansible/bootstrap.yml host bootstrap run after every apply (preflight, packages, GPU check)
  kubespray/            versions.json (the default and tested Kubespray releases) and group_vars
```

## Stack contract

Every stack:

- declares an empty `backend "http" {}` (the runner points it at the plugin's state backend);
- reads the environment definition from `var.xgpu_environment` (JSON: `name`, `project_id`,
  `location`, `image`, `pools[]` with `role`, `count` and `type.sku`) and the runner's SSH key from
  `var.ssh_public_key`;
- outputs `inventory`: a list of `{name, external_uid, address, private_address, role, sku}` where
  `role` is `vps`, `control_plane` or `worker`, and `network`: `{provider, location, domain}`
  (hosts of one Kubespray cluster share one `domain`).

`template.json` names the template, its `provider` (the cloud profile it runs with) and `kind`
(`vps` or `kubespray`, as in the environment definition), the SSH user of its images, the stages
after Terraform (`ansible`, then `kubespray` for clusters) and a `topology` for the plugin's views.

## Changing a template

Edit the files, then refresh the provider lock (the runner runs `terraform init -lockfile=readonly`):

```sh
docker run --rm -v "$PWD/templates/terraform:/t" -w /t/<id> hashicorp/terraform \
  providers lock -platform=linux_amd64 -platform=linux_arm64
```

CI validates every stack (`terraform validate`) and the playbook (`ansible-playbook --syntax-check`)
inside the runner image.
