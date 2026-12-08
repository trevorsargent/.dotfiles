-- See https://wiki.hypr.land/Configuring/Basics/Variables/ for more

-- hyprcolumns (~/Code/hyprcolumns, built with cmake) provides the "columns"
-- layout; fall back to master on a machine that hasn't built it
local columns = os.getenv("HOME") .. "/Code/hyprcolumns/build/hyprcolumns.so"
local plugin = io.open(columns)
local hasColumns = plugin ~= nil
if plugin then plugin:close() end
if hasColumns then
    hl.plugin.load(columns)
end

hl.config({
    general = {
        gaps_in = 4,
        gaps_out = 0,
        border_size = 1,
        col = {
            active_border = { colors = { "rgba(ffffff55)", "rgba(ffffff33)" }, angle = 45 },
            inactive_border = "rgba(ffffff00)",
        },
        layout = hasColumns and "columns" or "master",
        resize_on_border = true,
    },

    debug = {
        disable_logs = false,
    },
})
