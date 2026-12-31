// hyprsnip: right-drag anywhere to snip a screen region.
//
// A right-button press is held back for a moment. If the pointer moves more than `threshold` px while
// the button is down, it becomes a selection box (drawn here, crosshair cursor); on release a box at
// least `min_size` px wide and tall runs `command X Y W H` (global logical coords; ui snip shows the
// copy / save menu). If the pointer didn't move, the press and release are replayed through Hyprland's
// normal input path, so ordinary right-clicks (context menus) still work.
// Left alone: any modifier held (SUPER+right-drag resizes windows), pointer-constrained apps (games),
// real-fullscreen windows, the lock screen, and the *content* of windows matching `passthrough` (apps with
// their own right-drag, e.g. glitch): there the press goes straight to the app. Their tab bar still snips.
//
// Also: popups close when you click outside them. Layer surfaces whose namespace is listed in `dismiss`
// (fuzzel menus = "launcher", the snip preview = "snip") get SIGTERM on a click outside them, and that
// click is used up (like closing any menu).

#define WLR_USE_UNSTABLE

#include <hyprland/src/plugins/PluginAPI.hpp>
#include <hyprland/src/Compositor.hpp>
#include <hyprland/src/config/ConfigValue.hpp>
#include <hyprland/src/config/values/types/IntValue.hpp>
#include <hyprland/src/config/values/types/StringValue.hpp>
#include <hyprland/src/config/values/types/ColorValue.hpp>
#include <hyprland/src/config/supplementary/executor/Executor.hpp>
#include <hyprland/src/desktop/state/FocusState.hpp>
#include <hyprland/src/desktop/view/window/Window.hpp>
#include <hyprland/src/event/EventBus.hpp>
#include <hyprland/src/managers/SeatManager.hpp>
#include <hyprland/src/managers/SessionLockManager.hpp>
#include <hyprland/src/managers/fullscreen/FullscreenController.hpp>
#include <hyprland/src/managers/input/InputManager.hpp>
#include <hyprland/src/pointer/cursor/CursorShapeOverrideController.hpp>
#include <hyprland/src/render/Renderer.hpp>
#include <hyprland/src/render/pass/RectPassElement.hpp>

#include <hyprland/src/desktop/state/LayerState.hpp>
#include <hyprland/src/desktop/view/LayerSurface.hpp>
#include <hyprland/src/desktop/view/window/WindowMetadata.hpp>
#include <hyprland/src/desktop/state/ViewState.hpp>
#include <hyprland/src/desktop/state/ViewHitTester.hpp>

#include <regex>

#include <csignal>
#include <format>
#include <sstream>

using namespace Render;

inline HANDLE PHANDLE = nullptr;

APICALL EXPORT std::string PLUGIN_API_VERSION() {
    return HYPRLAND_API_VERSION;
}

constexpr uint32_t BTN_RIGHT_CODE = 273;

static struct {
    SP<Config::Values::CStringValue> command, dismiss, passthrough;
    SP<Config::Values::CIntValue>    threshold, minSize;
    SP<Config::Values::CColorValue>  color;
} g_cfg;

enum eState { IDLE, ARMED, SELECTING };

static struct {
    eState                 state = IDLE;
    IPointer::SButtonEvent press;
    Vector2D               start, end;
    bool                   replaying = false;
} g_s;

static CBox selection() {
    const double x0 = std::min(g_s.start.x, g_s.end.x), y0 = std::min(g_s.start.y, g_s.end.y);
    return CBox{x0, y0, std::abs(g_s.end.x - g_s.start.x), std::abs(g_s.end.y - g_s.start.y)};
}

static void damageSelection() {
    if (g_pHyprRenderer)
        g_pHyprRenderer->damageBox(selection().expand(4));
}

// `passthrough`: comma list of rules, each "class:REGEX" or "title:REGEX" (a bare REGEX = class), searched
// in the window's class / title. Compiled once per config value.
static bool passthroughWindow(const PHLWINDOW& w) {
    static std::string                                    cached = "\x01";
    static std::vector<std::pair<bool, std::regex>>       rules; // (is title rule, regex)
    const std::string&                                    cfg = g_cfg.passthrough->value();
    if (cfg != cached) {
        cached = cfg;
        rules.clear();
        std::stringstream ss(cfg);
        std::string       item;
        while (std::getline(ss, item, ',')) {
            item.erase(0, item.find_first_not_of(' '));
            item.erase(item.find_last_not_of(' ') + 1);
            if (item.empty())
                continue;
            bool title = item.starts_with("title:");
            if (title)
                item = item.substr(6);
            else if (item.starts_with("class:"))
                item = item.substr(6);
            try {
                rules.emplace_back(title, std::regex(item, std::regex::ECMAScript | std::regex::icase));
            } catch (const std::regex_error&) {
                HyprlandAPI::addNotification(PHANDLE, "[hyprsnip] bad passthrough rule: " + item, CHyprColor{1.0, 0.5, 0.2, 1.0}, 5000);
            }
        }
    }
    for (const auto& [title, re] : rules)
        if (std::regex_search(title ? w->metadata().title() : w->metadata().appID(), re))
            return true;
    return false;
}

static bool shouldIgnore() {
    if (g_pInputManager->getModsFromAllKBs())
        return true;
    if (g_pSessionLockManager && g_pSessionLockManager->isSessionLocked())
        return true;
    if (g_pInputManager->isConstrained())
        return true;
    const auto W = Desktop::focusState()->window();
    if (W && Fullscreen::controller()->getFullscreenModes(W).internal == Fullscreen::FSMODE_FULLSCREEN)
        return true;
    // over the content of a passthrough app (its own right-drag): leave it alone. Its tab bar is outside the
    // main surface box, so snipping from the header still works.
    const Vector2D C     = g_pInputManager->getMouseCoordsInternal();
    const auto     UNDER = Desktop::viewState()->hitTest().windowAt(C, Desktop::View::RESERVED_EXTENTS | Desktop::View::INPUT_EXTENTS | Desktop::View::ALLOW_FLOATING);
    if (UNDER && !g_cfg.passthrough->value().empty() && UNDER->getWindowMainSurfaceBox().containsPoint(C) && passthroughWindow(UNDER))
        return true;
    return false;
}

// deliver the held-back press (and optionally a release) the normal way
static void replay(bool withRelease) {
    const auto MOUSE = g_pSeatManager->m_mouse.lock();
    g_s.replaying    = true;
    auto e           = g_s.press;
    g_pInputManager->onMouseButton(e, MOUSE);
    if (withRelease) {
        e.state = WL_POINTER_BUTTON_STATE_RELEASED;
        g_pInputManager->onMouseButton(e, MOUSE);
    }
    g_s.replaying = false;
}

static void finishSelection() {
    damageSelection();
    Pointer::Cursor::overrideController->unsetOverride(Pointer::Cursor::CURSOR_OVERRIDE_SPECIAL_ACTION);
    const CBox B = selection().round();
    g_s.state    = IDLE;
    const int MIN = std::max<int64_t>(1, g_cfg.minSize->value());
    if (B.w < MIN || B.h < MIN || g_cfg.command->value().empty())
        return;
    Config::Supplementary::executor()->spawn(std::format("{} {} {} {} {}", g_cfg.command->value(), (int)B.x, (int)B.y, (int)B.w, (int)B.h));
}

// a press outside an open popup (listed namespace) closes it; returns true if one was closed
static bool dismissPopups() {
    const std::string LIST = "," + g_cfg.dismiss->value() + ",";
    if (LIST == ",,")
        return false;
    const Vector2D C = g_pInputManager->getMouseCoordsInternal();
    bool           closed = false;
    for (const auto& ls : Desktop::layerState()->layers()) {
        if (!Desktop::View::validMapped(ls) || ls->m_namespace.empty() || !LIST.contains("," + ls->m_namespace + ","))
            continue;
        if (ls->m_geometry.containsPoint(C))
            continue;
        const pid_t PID = ls->getPID();
        if (PID > 1) {
            kill(PID, SIGTERM);
            closed = true;
        }
    }
    return closed;
}

static void onButton(const IPointer::SButtonEvent& e, Event::SCallbackInfo& info) {
    if (g_s.replaying || info.cancelled)
        return;

    if (e.state == WL_POINTER_BUTTON_STATE_PRESSED && g_s.state == IDLE && dismissPopups()) {
        info.cancelled = true;
        return;
    }

    if (e.button != BTN_RIGHT_CODE) {
        // another button while the right one is held: it was a normal right-press after all
        if (g_s.state == ARMED && e.state == WL_POINTER_BUTTON_STATE_PRESSED) {
            g_s.state = IDLE;
            replay(false);
        }
        return;
    }

    if (e.state == WL_POINTER_BUTTON_STATE_PRESSED) {
        if (g_s.state != IDLE || shouldIgnore())
            return;
        info.cancelled = true;
        g_s.state      = ARMED;
        g_s.press      = e;
        g_s.start = g_s.end = g_pInputManager->getMouseCoordsInternal();
        return;
    }

    // released
    if (g_s.state == ARMED) {
        info.cancelled = true;
        g_s.state      = IDLE;
        replay(true);
    } else if (g_s.state == SELECTING) {
        info.cancelled = true;
        finishSelection();
    }
}

static void onMove() {
    if (g_s.state == IDLE)
        return;
    const Vector2D C = g_pInputManager->getMouseCoordsInternal();
    if (g_s.state == ARMED) {
        if (C.distance(g_s.start) < std::max<int64_t>(1, g_cfg.threshold->value()))
            return;
        g_s.state = SELECTING;
        Pointer::Cursor::overrideController->setOverride("crosshair", Pointer::Cursor::CURSOR_OVERRIDE_SPECIAL_ACTION);
    }
    damageSelection();
    g_s.end = C;
    damageSelection();
}

static void onRender(const Event::SRenderStageEvent& ev) {
    if (g_s.state != SELECTING || ev.stage != RENDER_LAST_MOMENT || !ev.context || !ev.monitor)
        return;
    const auto MON   = ev.monitor;
    const auto local = [&](CBox b) { return b.translate(-MON->m_position).scale(MON->m_scale).round(); };
    const CBox B     = selection();
    if (B.empty())
        return;
    const auto COL = CHyprColor{static_cast<uint64_t>(g_cfg.color->value())};
    auto&      ctx = ev.context->get();

    CRectPassElement::SRectData fill;
    fill.color = COL;
    fill.color.a *= 0.12;
    fill.box = local(B);
    g_pHyprRenderer->addPassElement(ctx, makeUnique<CRectPassElement>(fill));

    const double T = 1.0; // border width (logical px)
    for (const CBox& edge : {CBox{B.x, B.y, B.w, T}, CBox{B.x, B.y + B.h - T, B.w, T}, CBox{B.x, B.y, T, B.h}, CBox{B.x + B.w - T, B.y, T, B.h}}) {
        CRectPassElement::SRectData d;
        d.color = COL;
        d.box   = local(edge);
        g_pHyprRenderer->addPassElement(ctx, makeUnique<CRectPassElement>(d));
    }
}

APICALL EXPORT PLUGIN_DESCRIPTION_INFO PLUGIN_INIT(HANDLE handle) {
    PHANDLE = handle;

    if (std::string{__hyprland_api_get_hash()} != std::string{__hyprland_api_get_client_hash()}) {
        HyprlandAPI::addNotification(PHANDLE, "[hyprsnip] version mismatch: rebuild against the running Hyprland", CHyprColor{1.0, 0.2, 0.2, 1.0}, 8000);
        throw std::runtime_error("[hyprsnip] version mismatch");
    }

    g_cfg.command   = makeShared<Config::Values::CStringValue>("plugin:hyprsnip:command", "Run on a finished selection, with args: X Y W H (empty = off)", "");
    g_cfg.dismiss   = makeShared<Config::Values::CStringValue>("plugin:hyprsnip:dismiss", "Layer namespaces (comma list) closed by a click outside them", "");
    g_cfg.passthrough = makeShared<Config::Values::CStringValue>("plugin:hyprsnip:passthrough",
                                                                 "Windows whose content keeps right-drag (comma list: class:RE / title:RE)", "");
    g_cfg.threshold = makeShared<Config::Values::CIntValue>("plugin:hyprsnip:threshold", "Pointer travel (px) with the right button down that starts a selection", 10);
    g_cfg.minSize   = makeShared<Config::Values::CIntValue>("plugin:hyprsnip:min_size", "Smallest selection (px, both sides) that opens the menu", 24);
    g_cfg.color     = makeShared<Config::Values::CColorValue>("plugin:hyprsnip:color", "Selection colour (border; the fill is a faint tint of it)", 0xffe4e4e7);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.command);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.threshold);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.dismiss);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.passthrough);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.minSize);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.color);

    static auto P1 = Event::bus()->m_events.input.mouse.button.listen([](IPointer::SButtonEvent e, Event::SCallbackInfo& info) { onButton(e, info); });
    static auto P2 = Event::bus()->m_events.input.mouse.move.listen([](Vector2D, Event::SCallbackInfo&) { onMove(); });
    static auto P3 = Event::bus()->m_events.render.stage.listen([](const Event::SRenderStageEvent& ev) { onRender(ev); });

    HyprlandAPI::reloadConfig();
    return {"hyprsnip", "Right-drag anywhere to snip a screen region", "Vessel", "0.1"};
}

APICALL EXPORT void PLUGIN_EXIT() {
    if (g_s.state == SELECTING)
        Pointer::Cursor::overrideController->unsetOverride(Pointer::Cursor::CURSOR_OVERRIDE_SPECIAL_ACTION);
    g_s = {};
}
