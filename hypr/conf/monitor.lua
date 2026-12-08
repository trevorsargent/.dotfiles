-- Dual LG UltraGear layout. Previous setups are backed up in ~/.local/state/hypr/monitor-backups/.
local outputs = require("conf.outputs")

hl.monitor({ output = outputs.left, mode = "3840x2160@144", position = "0x0", scale = 1, bitdepth = 8 })
hl.monitor({ output = outputs.right, mode = "3840x2160@240", position = "3840x0", scale = 1, bitdepth = 8 })
hl.monitor({ output = outputs.aux, mode = "480x1920@60", position = "3240x2160", scale = 1.6, transform = 3 })
