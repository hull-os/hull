return {
    color = {
        desktop     = "$hl_color_desktop",
        surface     = "$hl_color_surface",
        surface_dim = "$hl_color_surface_dim",
        bar         = "$hl_color_bar",
        border      = "$hl_color_border",
        focus       = "$hl_color_focus",
        text        = "$hl_color_text",
        text_dim    = "$hl_color_text_dim",
        handle      = "$hl_color_handle",
        hover       = "$hl_color_hover",
        pressed     = "$hl_color_pressed",
    },
    font   = { ui = "$font_ui", size_tab = $font_size_tab },
    layout = { tab_height = $layout_tab_height, gap = $layout_gap, border = $layout_border, window_radius = $layout_window_radius },
    tabs   = { slant = $tabs_slant, max_width = $tabs_max_width, radius = $tabs_radius, flare = $tabs_flare, handle = $tabs_handle, inactive_alpha = $tabs_inactive_alpha },
    glass  = { inactive_window = $glass_inactive_window, blur_size = $glass_blur_size, blur_passes = $glass_blur_passes },
    motion = { speed = $motion_speed },
    cursor = "$cursor_theme",  -- plain-light (dark themes) / plain-dark (light themes): design-system/cursors
}
