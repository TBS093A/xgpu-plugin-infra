terraform {
  required_version = ">= 1.6"

  # The runner points the empty HTTP backend at the plugin's state API (TF_HTTP_* variables).
  backend "http" {}

  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = ">= 1.49, < 2.0"
    }
  }
}

# HCLOUD_TOKEN comes from the environment's cloud profile, injected by the runner.
provider "hcloud" {}
