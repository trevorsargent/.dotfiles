-- Physical connectors live here. Everything else refers to monitors by role.
local outputs = {
    left = "DP-5",
    right = "DP-4",
    aux = "HDMI-A-2",
}

outputs.notifications = outputs.left
outputs.lock = outputs.left

return outputs
