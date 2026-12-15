variable "xgpu_environment" {
  description = "The environment definition saved in the plugin (JSON), passed by the runner."
  type        = string
}

variable "ssh_public_key" {
  description = "Public half of the environment's SSH key; the runner keeps the private half."
  type        = string
}

variable "ssh_source_cidrs" {
  description = "Where SSH is accepted from (key authentication only)."
  type        = list(string)
  default     = ["0.0.0.0/0", "::/0"]
}

variable "restore_image" {
  description = "Image ID from a verified checkpoint of this environment."
  type        = string
  default     = ""
}
