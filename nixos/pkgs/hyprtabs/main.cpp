// hyprtabs: draws Hyprland group tabs as Chrome-style trapezoids.
//
// Only CHyprGroupBarDecoration::draw is replaced. Clicking, dragging,
// drop-into-group and scrolling stay Hyprland's own code. Tabs are
// left-aligned with a maximum width; onInputOnDeco is wrapped so dragging
// from the empty part of the strip can't hit a non-existent tab.

#define WLR_USE_UNSTABLE

#include <any>
#include <string>
#include <unordered_map>
#include <vector>
#include <algorithm>
#include <cmath>

#include <hyprland/src/plugins/PluginAPI.hpp>
#include <hyprland/src/Compositor.hpp>
#include <hyprland/src/config/ConfigValue.hpp>
#include <hyprland/src/config/shared/complex/ComplexDataTypes.hpp>
#include <hyprland/src/config/values/types/IntValue.hpp>
#include <hyprland/src/config/values/types/BoolValue.hpp>
#include <hyprland/src/config/values/types/StringValue.hpp>
#include <hyprland/src/desktop/view/Group.hpp>
#include <hyprland/src/desktop/view/window/Window.hpp>
#include <hyprland/src/desktop/view/window/WindowGroupMembership.hpp>
#include <hyprland/src/desktop/view/window/WindowPresentation.hpp>
#include <hyprland/src/desktop/state/FocusState.hpp>
#include <hyprland/src/desktop/state/WindowState.hpp>
#include <hyprland/src/render/Renderer.hpp>
#include <hyprland/src/render/pass/TexPassElement.hpp>
#include <hyprland/src/render/WindowRenderPresentation.hpp>
#include <hyprland/src/render/decorations/DecorationPositioner.hpp>
#include <hyprland/src/event/EventBus.hpp>
#include <hyprland/src/config/supplementary/executor/Executor.hpp>
#include <hyprland/src/config/lua/bindings/LuaBindingsInternal.hpp>
#include <hyprland/src/managers/eventLoop/EventLoopManager.hpp>
#include <hyprland/src/managers/fullscreen/FullscreenController.hpp>
#include <hyprland/src/desktop/view/window/WindowGroupMembership.hpp>
#include <hyprland/src/layout/LayoutManager.hpp>
#include <hyprland/src/layout/space/Space.hpp>
#include <hyprland/src/layout/target/Target.hpp>
#include <hyprland/src/managers/input/InputManager.hpp>
#include <hyprland/src/render/pass/RectPassElement.hpp>
#include <hyprland/src/desktop/state/ViewState.hpp>
#include <hyprland/src/desktop/state/ViewHitTester.hpp>
#include <hyprland/src/pointer/cursor/CursorShapeOverrideController.hpp>
#include <hyprland/src/config/values/types/ColorValue.hpp>
#include <hyprland/src/layout/supplementary/DragController.hpp>

extern "C" {
#include <lua.h>
#include <lauxlib.h>
}
#include <chrono>
#include <filesystem>
#include <sstream>
#include <cstdlib>

#define private public
#include <hyprland/src/render/decorations/CHyprGroupBarDecoration.hpp>
#undef private

#include <pango/pangocairo.h>

using namespace Render;

inline HANDLE PHANDLE = nullptr;

APICALL EXPORT std::string PLUGIN_API_VERSION() {
    return HYPRLAND_API_VERSION;
}

typedef void (*origDrawFn)(CHyprGroupBarDecoration*, CRenderContext&, PHLMONITOR, float const&, const SWindowRenderPresentation&);
typedef bool (*origInputFn)(CHyprGroupBarDecoration*, const eInputType, const Vector2D&, std::any);

static CFunctionHook* g_drawHook  = nullptr;
static CFunctionHook* g_inputHook = nullptr;

static struct {
    SP<Config::Values::CBoolValue> enabled, merge;
    SP<Config::Values::CIntValue>  slant, maxWidth, radius, flare;
    SP<Config::Values::CBoolValue> alwaysTabs, floatingBar;
    SP<Config::Values::CStringValue> plusCommand;
    SP<Config::Values::CIntValue>    handleSize;
    SP<Config::Values::CColorValue>  handleColor, sideColor, sideHoverColor, hoverColor, pressedColor;
    SP<Config::Values::CStringValue> iconCommand;
    SP<Config::Values::CIntValue>    iconSize;
    SP<Config::Values::CStringValue> titleMap;
} g_cfg;

static CFunctionHook* g_dragEndHook = nullptr;
static CFunctionHook* g_posHook     = nullptr;
static bool           g_shuttingDown = false;

// windows whose tab strip was drawn recently, for hover damage
static std::vector<PHLWINDOWREF> g_barOwners;

// plain press on a tab; becomes a drag once the cursor moves far enough
static struct {
    bool         armed = false;
    PHLWINDOWREF owner;
    Vector2D     pressPos;
} g_tabPress;
constexpr double TAB_DRAG_THRESHOLD = 8;

// a tab being dragged: the real window is hidden and a tab-shaped chip follows the cursor
static struct {
    bool         active = false;
    PHLWINDOWREF win;
    std::string  title;
    std::string  appID;
    Vector2D     grabOffset; // cursor position inside the chip
    double       width = 0;
    CBox         ghost, tint; // global logical; empty = none
    // the tab strip the chip hovers: its tabs slide apart to open a slot where the tab will land
    const void*  gapGroup = nullptr;
    int          gapIdx   = -1;
    CBox         gapBox; // that strip, for damage
} g_drag;

// a strip's slide: how far its drop slot is open (0..1) and how far each tab has moved right (in slots), eased
// toward where the dragged tab would put them. Keyed by group; an entry goes once its strip is closed and still.
struct SStripSlide {
    double                                   open = 0;
    std::unordered_map<const void*, double>  shift; // by member window
    std::chrono::steady_clock::time_point    last;
};
static std::unordered_map<const void*, SStripSlide> g_slide;
constexpr double SLIDE_TAU = 0.06; // s; time constant of the ease

static void damageDrag() {
    for (const auto& b : {g_drag.ghost, g_drag.gapBox, g_drag.tint})
        if (!b.empty())
            g_pHyprRenderer->damageBox(b.copy().expand(4));
}

static void finishDrag() {
    if (!g_drag.active)
        return;
    damageDrag();
    if (const auto W = g_drag.win.lock(); W && validMapped(W)) {
        const auto G = W->grouping().group();
        if (!G || G->current() == W)
            W->presentation().alpha(Desktop::View::WINDOW_ALPHA_LAYOUT)->setValueAndWarp(1.F);
        g_pHyprRenderer->damageWindow(W);
    }
    g_drag = {};
}

static bool  pendingFor(PHLWINDOW w);
static float stripSlotWidth(CHyprGroupBarDecoration* self, double slots);

static void updateDrag(const Vector2D& C) {
    if (!g_drag.active)
        return;
    const auto DRAGGED = g_drag.win.lock();
    if (!DRAGGED || !g_layoutManager->dragController()->target()) {
        finishDrag();
        return;
    }
    static auto PHEIGHT   = CConfigValue<Config::INTEGER>("group:groupbar:height");
    static auto PINNERGAP = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");

    damageDrag();
    g_drag.ghost    = CBox{C - g_drag.grabOffset, Vector2D{g_drag.width, (double)*PHEIGHT}};
    g_drag.tint     = {};
    g_drag.gapGroup = nullptr;
    g_drag.gapIdx   = -1;
    g_drag.gapBox   = {};

    const auto TARGET = Desktop::viewState()->hitTest().windowAt(C, Desktop::View::RESERVED_EXTENTS | Desktop::View::INPUT_EXTENTS | Desktop::View::ALLOW_FLOATING, DRAGGED);
    if (TARGET) {
        const auto DECO = TARGET->presentation().decoration(DECORATION_GROUPBAR);
        auto*      GB   = DECO ? sc<CHyprGroupBarDecoration*>(DECO.get()) : nullptr;
        if (GB && TARGET->grouping().group() && GB->assignedBoxGlobal().containsPoint(C)) {
            // dropping on a tab strip: the slot nearest the chip's centre opens up (laid out as if the tab were in)
            const auto   G    = TARGET->grouping().group();
            const int    N    = G->size();
            const auto   BOX  = GB->assignedBoxGlobal();
            const double SW   = stripSlotWidth(GB, N + 1 + (pendingFor(TARGET) ? 1 : 0));
            const double CX   = g_drag.ghost.x + g_drag.ghost.w / 2;
            g_drag.gapGroup   = G.get();
            g_drag.gapIdx     = std::clamp((int)std::lround((CX - BOX.x - SW / 2) / (SW + *PINNERGAP)), 0, N);
            g_drag.gapBox     = BOX;
        } else if (!TARGET->isFloating()) {
            // dropping on a window: it will be placed beside it
            g_drag.tint = TARGET->layoutTarget()->position();
        }
    }
    damageDrag();
}

static std::string tabTitle(const PHLWINDOW& w);

static void startDrag(const PHLWINDOW& w, const Vector2D& grabOffset, double width) {
    if (!w)
        return;
    g_drag.active     = true;
    g_drag.win        = w;
    g_drag.title      = tabTitle(w);
    g_drag.appID      = w->metadata().appID();
    g_drag.grabOffset = grabOffset;
    g_drag.width      = width;
    w->presentation().alpha(Desktop::View::WINDOW_ALPHA_LAYOUT)->setValueAndWarp(0.F);
    g_pHyprRenderer->damageWindow(w);
    updateDrag(g_pInputManager->getMouseCoordsInternal());
}
static Vector2D                  g_lastCursor;

static CHyprColor mix(const CHyprColor& a, const CHyprColor& b, float t) {
    return CHyprColor{a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, a.a + (b.a - a.a) * t};
}
typedef bool (*origDragEndFn)(void*);

// the next window that opens before `deadline` joins `target`'s group (set by hl.plugin.hyprtabs.open_in)
static struct {
    PHLWINDOWREF                          target;
    std::chrono::steady_clock::time_point deadline, start;
} g_pending;

// is a tab on its way into w's group (open_in waiting for its window)? Then the strip shows a loading tab.
static bool pendingFor(PHLWINDOW w) {
    const auto T = g_pending.target.lock();
    if (!T || !w || std::chrono::steady_clock::now() >= g_pending.deadline)
        return false;
    const auto G = T->grouping().group();
    return T == w || (G && G == w->grouping().group());
}

constexpr int PLUS_GAP    = 4;  // px kept free right of the + tab

// the + is a short tab under the end of the stack: one tab height wide plus one slant, starting where the last tab ends
static double plusWidth() {
    static auto PHEIGHT = CConfigValue<Config::INTEGER>("group:groupbar:height");
    return *PHEIGHT + g_cfg.slant->value();
}

// one tab slot's width in a strip laid out for `slots` tabs (the + and full-screen tabs take the right end)
static float stripSlotWidth(CHyprGroupBarDecoration* self, double slots) {
    static auto PINNERGAP = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");
    const bool  FLOAT     = self->m_window->isFloating();
    const bool  PLUS      = !FLOAT && !g_cfg.plusCommand->value().empty();
    const float AREAW     = self->assignedBoxGlobal().w - (PLUS ? plusWidth() + PLUS_GAP : 0) - (FLOAT ? 0 : plusWidth());
    float       w         = (AREAW - *PINNERGAP * (slots - 1)) / (float)std::max(slots, 1.0);
    if (g_cfg.maxWidth->value() > 0 && !FLOAT)
        w = std::min<float>(w, g_cfg.maxWidth->value());
    return w;
}

// eases a strip's slide one frame on; returns how far its drop slot is open and fills each tab's shift (slots).
// `moving` says it hasn't settled (draw again).
static double stripSlide(const void* group, const std::vector<PHLWINDOWREF>& members, std::vector<double>& shifts, bool& moving) {
    shifts.assign(members.size(), 0);
    moving         = false;
    const bool HERE = g_drag.active && g_drag.gapGroup == group;
    auto       it   = g_slide.find(group);
    if (!HERE && it == g_slide.end())
        return 0;
    auto&      S   = g_slide[group];
    const auto NOW = std::chrono::steady_clock::now();
    const double DT = S.last.time_since_epoch().count() == 0 ? 0 : std::chrono::duration<double>(NOW - S.last).count();
    S.last          = NOW;
    const double K  = 1 - std::exp(-std::min(DT, 0.1) / SLIDE_TAU);
    const auto step = [&](double& v, double target) {
        v += (target - v) * K;
        if (std::abs(target - v) < 0.002)
            v = target;
        else
            moving = true;
    };
    step(S.open, HERE ? 1 : 0);
    for (size_t i = 0; i < members.size(); ++i) {
        double& v = S.shift[members[i].lock().get()];
        step(v, HERE && (int)i >= g_drag.gapIdx ? 1 : 0);
        shifts[i] = v;
    }
    const double OPEN = S.open;
    if (!moving && !HERE)
        g_slide.erase(group);
    return OPEN;
}

// the loading tab's visible width: starts as narrow as the + tab and grows to a full tab slot (ease-out, ~2.5 s)
static double loadingWidth(double slotW) {
    const double T = std::chrono::duration<double>(std::chrono::steady_clock::now() - g_pending.start).count() / 2.5;
    const double E = 1 - std::pow(1 - std::clamp(T, 0.0, 1.0), 3);
    const double P = std::min(plusWidth(), slotW);
    return P + (slotW - P) * E;
}
constexpr int CLOSE_SIZE  = 16; // hit area of the x button (logical px)
constexpr int CLOSE_INSET = 6;  // gap between the x and the tab's right slant

// is (lx, ly) inside the slanted block around a tab's x? lx from the tab slot's left edge, ly from the strip's
// top, logical px. The block's right edge is the tab's right slant, its left edge that slant moved left by its
// width (wide enough to centre the x), so the whole block is the close button.
static bool inCloseBlock(double lx, double ly, double slotW, double stripH, bool nextActive) {
    if (ly < 0 || ly > stripH || stripH <= 0)
        return false;
    const double S  = g_cfg.slant->value();
    const double XS = slotW - S * (stripH - ly) / stripH; // the tab's right slant at this height
    // next to the active tab the block runs on under it and is wider (see renderTab)
    const double W  = nextActive ? 2 * S + 2 * CLOSE_INSET + CLOSE_SIZE : S + 2 * CLOSE_INSET + CLOSE_SIZE;
    return lx >= XS - W && lx <= (nextActive ? slotW : XS);
}

static CBox plusBoxGlobal(CHyprGroupBarDecoration* self, int nTabs, double extra = 0) {
    static auto PINNERGAP = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");
    static auto PHEIGHT   = CConfigValue<Config::INTEGER>("group:groupbar:height");
    const auto  BOX       = self->assignedBoxGlobal();
    return CBox{BOX.x + nTabs * (self->m_barWidth + *PINNERGAP) + extra, BOX.y + BOX.h - *PHEIGHT, plusWidth(), (double)*PHEIGHT};
}

// full-screen button: right end of every tab strip; toggles that window's full screen (Hyprland's maximized
// mode, which keeps the tabs; it also drops a window out of real fullscreen)
static CBox fsBoxGlobal(CHyprGroupBarDecoration* self) {
    static auto PHEIGHT = CConfigValue<Config::INTEGER>("group:groupbar:height");
    const auto  BOX     = self->assignedBoxGlobal();
    return CBox{BOX.x + BOX.w - plusWidth(), BOX.y + BOX.h - *PHEIGHT, plusWidth(), (double)*PHEIGHT};
}

static void toggleFullscreen(const PHLWINDOW& w) {
    if (!w || !validMapped(w))
        return;
    const bool FS = Fullscreen::controller()->getFullscreenModes(w).internal != Fullscreen::FSMODE_NONE;
    Fullscreen::controller()->setFullscreenMode(w, FS ? Fullscreen::FSMODE_NONE : Fullscreen::FSMODE_MAXIMIZED, std::nullopt, true);
}

// ---------------------------------------------------------------------------
// The Claude terminal's sidebar (ui-sidebar: windows tagged "sidebar", tiled to the terminal's right) looks like
// part of the terminal's window: each sidebar window reserves a second row above its tabs, where it draws the
// terminal's strip carrying on (its top line, and the terminal's full-screen button at the far right); its own tabs
// sit in the row below, inside that frame. Each window draws only in its own space (no drawing across windows).

static bool isSidebar(const PHLWINDOW& w) {
    return w && w->m_ruleApplicator && w->m_ruleApplicator->m_tagKeeper.isTagged("sidebar");
}

// A floating window (a dialog, a picker such as browse-picker, anything floated with Super+V) gets a bar too: one tab
// across the whole width, its x in the top-right corner, dragged to move the window. Not for Hyprland's invisible
// XWayland drag helpers (no class, no title), no-focus windows, tiny windows, or windows tagged "nobar".
static bool floatingBar(const PHLWINDOW& w) {
    if (!w || !w->isFloating() || !g_cfg.floatingBar->value())
        return false;
    if (w->metadata().appID().empty() && w->metadata().title().empty())
        return false;
    if (w->m_ruleApplicator && (w->m_ruleApplicator->noFocus().valueOr(false) || w->m_ruleApplicator->m_tagKeeper.isTagged("nobar")))
        return false;
    const auto SIZE = w->sizeAnimation()->goal();
    return SIZE.x >= 200 && SIZE.y >= 100;
}

static bool shownTile(const PHLWINDOW& w) {
    return w && validMapped(w) && !w->isHidden() && !w->isFloating() && w->layoutTarget() && w->m_workspace &&
           !Fullscreen::controller()->isFullscreen(w);
}

// a sidebar window's terminal: the shown, non-sidebar tile whose right edge meets the sidebar's left edge
static PHLWINDOW sidebarAnchor(const PHLWINDOW& sb) {
    if (!isSidebar(sb) || !shownTile(sb))
        return nullptr;
    const auto S = sb->layoutTarget()->position();
    for (auto& w : Desktop::windowState()->windows()) {
        if (w == sb || isSidebar(w) || !shownTile(w) || w->m_workspace != sb->m_workspace)
            continue;
        const auto A = w->layoutTarget()->position();
        if (std::abs(A.x + A.w - S.x) <= 3 && std::abs(A.y - S.y) <= 3)
            return w;
    }
    return nullptr;
}

// a terminal's shown sidebar window (the one to its right), if any
static PHLWINDOW sidebarOf(const PHLWINDOW& w) {
    if (!w || isSidebar(w) || !shownTile(w))
        return nullptr;
    for (auto& sb : Desktop::windowState()->windows())
        if (isSidebar(sb) && sidebarAnchor(sb) == w)
            return sb;
    return nullptr;
}

static double oneBarHeight() {
    static auto PHEIGHT          = CConfigValue<Config::INTEGER>("group:groupbar:height");
    static auto PINDICATORGAP    = CConfigValue<Config::INTEGER>("group:groupbar:indicator_gap");
    static auto PINDICATORHEIGHT = CConfigValue<Config::INTEGER>("group:groupbar:indicator_height");
    static auto POUTERGAP        = CConfigValue<Config::INTEGER>("group:groupbar:gaps_out");
    return *POUTERGAP + *PINDICATORHEIGHT + *PINDICATORGAP + *PHEIGHT;
}

// the extra height a window's strip reserves: a sidebar window next to its terminal gets the terminal's row
static double extraTop(const PHLWINDOW& w) {
    return g_cfg.enabled->value() && sidebarAnchor(w) ? oneBarHeight() : 0;
}

// the terminal's full-screen button, drawn at the far right of the sidebar's upper row
static CBox sidebarFsBoxGlobal(CHyprGroupBarDecoration* self) {
    static auto PHEIGHT = CConfigValue<Config::INTEGER>("group:groupbar:height");
    const auto  BOX     = self->assignedBoxGlobal();
    return CBox{BOX.x + BOX.w - plusWidth(), BOX.y + BOX.h - oneBarHeight() - *PHEIGHT, plusWidth(), (double)*PHEIGHT};
}

typedef SDecorationPositioningInfo (*origPosFn)(CHyprGroupBarDecoration*);
static SDecorationPositioningInfo hkPositioning(CHyprGroupBarDecoration* self) {
    auto info = ((origPosFn)g_posHook->m_original)(self);
    if (info.desiredExtents.topLeft.y > 0)
        info.desiredExtents.topLeft.y += extraTop(self->m_window.lock());
    return info;
}

static std::unordered_map<std::string, SP<ITexture>> g_texCache;

// ---------------------------------------------------------------------------
// App icons: `icon_command CLASS OUT.png SIZE` (ui-app-icon) finds the app's icon and writes a PNG into
// ~/.cache/hyprtabs/icons/. It runs once per class, in the background; until the file exists the tab is drawn
// without an icon (it appears on the next redraw). Delete the cache folder to re-resolve icons.
struct SIconState {
    bool                                  found     = false;
    bool                                  requested = false;
    int                                   attempts  = 0;
    std::chrono::steady_clock::time_point lastCheck, lastRequest;
    std::filesystem::file_time_type       mtime{};
};
static std::unordered_map<std::string, SIconState> g_icons;

// title_map = "class=Name,class2=Name2": those windows' tabs show a fixed name instead of the window title.
// A key "tag:t" matches windows tagged t instead (checked before classes), e.g. two accounts of one app.
static std::string tabTitle(const PHLWINDOW& w) {
    const std::string& T = w->metadata().title();
    if (!g_cfg.titleMap || g_cfg.titleMap->value().empty())
        return T;
    static std::string                                  cachedSpec;
    static std::unordered_map<std::string, std::string> map;
    static std::vector<std::pair<std::string, std::string>> byTag;
    if (cachedSpec != g_cfg.titleMap->value()) {
        cachedSpec = g_cfg.titleMap->value();
        map.clear();
        byTag.clear();
        std::stringstream ss(cachedSpec);
        std::string       item;
        while (std::getline(ss, item, ',')) {
            const auto EQ = item.find('=');
            if (EQ == std::string::npos)
                continue;
            auto trim = [](std::string v) {
                v.erase(0, v.find_first_not_of(" \t"));
                v.erase(v.find_last_not_of(" \t") + 1);
                return v;
            };
            const auto KEY = trim(item.substr(0, EQ));
            if (KEY.starts_with("tag:"))
                byTag.emplace_back(KEY.substr(4), trim(item.substr(EQ + 1)));
            else
                map[KEY] = trim(item.substr(EQ + 1));
        }
    }
    if (w->m_ruleApplicator)
        for (const auto& [TAG, NAME] : byTag)
            if (w->m_ruleApplicator->m_tagKeeper.isTagged(TAG))
                return NAME;
    if (auto it = map.find(w->metadata().appID()); it != map.end())
        return it->second;
    return T;
}

static std::string iconFor(const std::string& appID) {
    if (appID.empty() || !g_cfg.iconCommand || g_cfg.iconCommand->value().empty())
        return "";
    std::string safe = appID;
    for (auto& c : safe)
        if (!std::isalnum((unsigned char)c) && c != '.' && c != '-' && c != '_')
            c = '_';
    const char*       HOME = std::getenv("HOME");
    const std::string dir  = std::string{HOME ? HOME : "/tmp"} + "/.cache/hyprtabs/icons";
    const std::string path = dir + "/" + safe + ".png";

    auto& st = g_icons[safe];
    std::error_code ec;
    const auto      NOW = std::chrono::steady_clock::now();
    if (st.found) {
        if (NOW - st.lastCheck < std::chrono::seconds(2))
            return path;
        st.lastCheck = NOW;
        if (std::filesystem::exists(path, ec)) {
            // the PNG was replaced (a new custom icon, or re-resolved): redraw tabs that used the old one
            if (const auto MT = std::filesystem::last_write_time(path, ec); !ec && MT != st.mtime) {
                st.mtime = MT;
                g_texCache.clear();
            }
            return path;
        }
        st = {}; // the cache was cleared: resolve again
    }
    if (st.requested && NOW - st.lastCheck < std::chrono::milliseconds(500))
        return "";
    st.lastCheck = NOW;
    if (std::filesystem::exists(path, ec)) {
        st.found = true;
        st.mtime = std::filesystem::last_write_time(path, ec);
        g_texCache.clear(); // tabs drawn before this icon existed (or with an older one) must be redrawn
        return path;
    }
    // ask (again) if never asked, or the last try produced nothing for 10 s (the cache was cleared, or the app's
    // icon was installed later); give up after 3 tries so an app without an icon costs nothing
    if (!st.requested || (st.attempts < 3 && NOW - st.lastRequest > std::chrono::seconds(10))) {
        st.requested   = true;
        st.lastRequest = NOW;
        st.attempts++;
        std::filesystem::create_directories(dir, ec);
        // icon_command may start with ~
        std::string cmd = g_cfg.iconCommand->value();
        if (cmd.starts_with("~/") && HOME)
            cmd = std::string{HOME} + cmd.substr(1);
        // Hyprland's own launcher: no thread of ours outlives a plugin unload
        Config::Supplementary::executor()->spawn(std::format("{} '{}' '{}' {}", cmd, safe, path, std::max<int64_t>(16, g_cfg.iconSize->value() * 4)));
    }
    return "";
}

// ---------------------------------------------------------------------------

// w/h are the full texture size. flareL/flareR (px, already scaled) add Chrome-style
// concave curves at the bottom corners; the tab body sits between them.
// tuckL/tuckR (px, already scaled) replace that side's slant with a straight side that runs on
// under the neighbouring tab (stacked tabs: the neighbour is drawn on top and hides it).
// side.a > 0 fills a slanted block at the right end that holds the x: its right edge is the tab's right
// side (corner curve + slant), its left edge the same curve moved left, wide enough to centre the x.
static SP<ITexture> renderTab(const std::string& title, const std::string& icon, int w, int h, float scale, const CHyprColor& bg, const CHyprColor& fg,
                              const std::string& font, int fontSize, int weight, int pad, double flareL, double flareR, double tuckL, double tuckR, const CHyprColor& side,
                              int textH, bool closeBtn, bool closeHover, double iconAlpha) {
    const double S = std::min<double>(g_cfg.slant->value() * scale, w / 3.0);
    const double K = std::min<double>(g_cfg.radius->value() * scale, h / 2.0);

    const auto   SURF = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
    const auto   CR   = cairo_create(SURF);

    cairo_save(CR);
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_paint(CR);
    cairo_restore(CR);

    cairo_set_antialias(CR, CAIRO_ANTIALIAS_BEST);

    // trapezoid body between x0 and x1: wide at the bottom (flush with the window),
    // slanted sides, rounded top corners, optional concave flares at the bottom
    const double x0 = flareL + tuckL, x1 = w - flareR - tuckR;
    const double dx = h > 0 ? S * K / h : 0; // horizontal travel along the slant for K vertical px

    cairo_new_path(CR);
    if (flareL > 0) {
        const double fy = flareL;                 // flare height
        const double sx = x0 + S * fy / h;        // point on the slant fy above the bottom
        cairo_move_to(CR, 0, h);
        cairo_curve_to(CR, x0 * 0.6, h, sx - S * 0.5 * fy / h, h - fy * 0.5, sx, h - fy);
    } else if (tuckL > 0) {
        cairo_move_to(CR, 0, h);
        cairo_line_to(CR, 0, 0);
    } else
        cairo_move_to(CR, x0, h);

    if (tuckL <= 0) {
        cairo_line_to(CR, x0 + S - dx, K);
        cairo_curve_to(CR, x0 + S, 0, x0 + S, 0, x0 + S + K, 0);
    }
    if (tuckR > 0) {
        cairo_line_to(CR, w, 0);
        cairo_line_to(CR, w, h);
    } else {
        cairo_line_to(CR, x1 - S - K, 0);
        cairo_curve_to(CR, x1 - S, 0, x1 - S, 0, x1 - S + dx, K);
    }

    if (tuckR > 0) {
    } else if (flareR > 0) {
        const double fy = flareR;
        const double sx = x1 - S * fy / h;
        cairo_line_to(CR, sx, h - fy);
        cairo_curve_to(CR, sx + S * 0.5 * fy / h, h - fy * 0.5, x1 + (w - x1) * 0.4, h, w, h);
    } else
        cairo_line_to(CR, x1, h);

    cairo_close_path(CR);
    cairo_set_source_rgba(CR, bg.r, bg.g, bg.b, bg.a);
    cairo_fill(CR);

    // block around the x: right edge = the tab's right side, left edge = that side moved left by W
    const double BCX = x1 - S - (CLOSE_INSET + CLOSE_SIZE / 2.0) * scale, BCY = textH / 2.0;
    const double W   = 2 * ((x1 - S * (h - BCY) / h) - BCX); // the right side at the x's height, minus the x's centre, twice
    const bool   BLOCK = side.a > 0 && closeBtn;

    cairo_new_path(CR);

    if (BLOCK) {
        // right edge: the tab's right side, flare included, so the block runs into the window-top line without
        // a break. Tucked under the active tab (tuckR), the visible right edge is the active tab's left side,
        // leaning the other way: the block reaches under it and is widened (WB) to keep the x centred.
        const double WB = tuckR > 0 ? 2 * (x1 - BCX) : W;
        cairo_new_path(CR);
        cairo_move_to(CR, x1 - S - K - WB, 0);
        if (tuckR > 0) {
            cairo_line_to(CR, w, 0);
            cairo_line_to(CR, w, h);
        } else {
            cairo_line_to(CR, x1 - S - K, 0);
            cairo_curve_to(CR, x1 - S, 0, x1 - S, 0, x1 - S + dx, K);
            if (flareR > 0) {
                const double fy = flareR, sx = x1 - S * fy / h;
                cairo_line_to(CR, sx, h - fy);
                cairo_curve_to(CR, sx + S * 0.5 * fy / h, h - fy * 0.5, x1 + (w - x1) * 0.4, h, w, h);
            } else
                cairo_line_to(CR, x1, h);
        }
        cairo_line_to(CR, x1 - WB, h);
        cairo_line_to(CR, x1 - S + dx - WB, K);
        cairo_curve_to(CR, x1 - S - WB, 0, x1 - S - WB, 0, x1 - S - K - WB, 0);
        cairo_close_path(CR);
        cairo_set_source_rgba(CR, side.r, side.g, side.b, side.a);
        cairo_fill(CR);
    }

    // app icon, left of the title (vertically centred in the tab)
    double iconW = 0;
    if (!icon.empty()) {
        const double IS = g_cfg.iconSize->value() * scale;
        const double AVAIL = (x1 - x0) - 2 * (S + pad * scale) - (closeBtn ? (CLOSE_SIZE + CLOSE_INSET) * scale : 0);
        if (IS > 0 && AVAIL >= IS + 4 * scale) {
            auto* ISURF = cairo_image_surface_create_from_png(icon.c_str());
            if (cairo_surface_status(ISURF) == CAIRO_STATUS_SUCCESS) {
                const int    IW = cairo_image_surface_get_width(ISURF), IH = cairo_image_surface_get_height(ISURF);
                const double ix = std::round(x0 + S + pad * scale), iy = std::round((textH - IS) / 2.0);
                cairo_save(CR);
                cairo_translate(CR, ix, iy);
                cairo_scale(CR, IS / std::max(1, IW), IS / std::max(1, IH));
                // an all-white PNG is a logo mask (ui-app-icon cut it from its background): draw it in the
                // text colour, like a font icon. Anything else (a greyscale icon) is drawn at iconAlpha, which dims
                // it on inactive tabs as much as the title is dimmed.
                cairo_surface_flush(ISURF);
                bool          isMask = cairo_image_surface_get_format(ISURF) == CAIRO_FORMAT_ARGB32;
                const auto*   D      = cairo_image_surface_get_data(ISURF);
                const int     STRIDE = cairo_image_surface_get_stride(ISURF);
                for (int y = 0; isMask && D && y < IH; ++y)
                    for (int x = 0; x < IW; ++x) {
                        const uint32_t P = *reinterpret_cast<const uint32_t*>(D + y * STRIDE + x * 4); // premultiplied ARGB
                        const uint8_t  A = P >> 24, R = (P >> 16) & 0xff, G = (P >> 8) & 0xff, B = P & 0xff;
                        if (R != A || G != A || B != A) {
                            isMask = false;
                            break;
                        }
                    }
                if (isMask) {
                    cairo_set_source_rgba(CR, fg.r, fg.g, fg.b, fg.a);
                    cairo_mask_surface(CR, ISURF, 0, 0);
                } else {
                    cairo_set_source_surface(CR, ISURF, 0, 0);
                    cairo_pattern_set_filter(cairo_get_source(CR), CAIRO_FILTER_GOOD);
                    cairo_paint_with_alpha(CR, fg.a * iconAlpha);
                }
                cairo_restore(CR);
                iconW = IS + 7 * scale;
            }
            cairo_surface_destroy(ISURF);
        }
    }

    // title, left aligned, ellipsized
    const int textW = (int)((x1 - x0) - 2 * (S + pad * scale) - iconW - (closeBtn ? (CLOSE_SIZE + CLOSE_INSET) * scale : 0));
    if (!title.empty() && textW > 8) {
        PangoLayout*          layout = pango_cairo_create_layout(CR);
        PangoFontDescription* desc   = pango_font_description_from_string(font.c_str());
        pango_font_description_set_absolute_size(desc, fontSize * scale * PANGO_SCALE);
        pango_font_description_set_weight(desc, (PangoWeight)weight);
        pango_layout_set_font_description(layout, desc);
        pango_layout_set_text(layout, title.c_str(), -1);
        pango_layout_set_single_paragraph_mode(layout, true);
        pango_layout_set_ellipsize(layout, PANGO_ELLIPSIZE_END);
        pango_layout_set_width(layout, textW * PANGO_SCALE);

        int tw = 0, th = 0;
        pango_layout_get_pixel_size(layout, &tw, &th);

        cairo_set_source_rgba(CR, fg.r, fg.g, fg.b, fg.a);
        cairo_move_to(CR, x0 + S + pad * scale + iconW, std::round((textH - th) / 2.0));
        pango_cairo_show_layout(CR, layout);

        pango_font_description_free(desc);
        g_object_unref(layout);
    }

    if (closeBtn) {
        const double cx  = x1 - S - (CLOSE_INSET + CLOSE_SIZE / 2.0) * scale;
        const double cy  = textH / 2.0;
        const double arm = 3.5 * scale;
        const bool   HOLE = side.a > 0; // the x is cut out of the side block: whatever is behind the tab shows through
        if (closeHover && !HOLE) {
            cairo_new_path(CR);
            cairo_arc(CR, cx, cy, CLOSE_SIZE / 2.0 * scale, 0, 2 * M_PI);
            cairo_set_source_rgba(CR, fg.r, fg.g, fg.b, 0.16);
            cairo_fill(CR);
        }
        cairo_set_line_width(CR, (HOLE ? 1.6 : 1.3) * scale);
        cairo_set_line_cap(CR, CAIRO_LINE_CAP_ROUND);
        if (HOLE)
            cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
        else
            cairo_set_source_rgba(CR, fg.r, fg.g, fg.b, closeHover ? fg.a : fg.a * 0.8);
        cairo_move_to(CR, cx - arm, cy - arm);
        cairo_line_to(CR, cx + arm, cy + arm);
        cairo_move_to(CR, cx + arm, cy - arm);
        cairo_line_to(CR, cx - arm, cy + arm);
        cairo_stroke(CR);
    }

    cairo_surface_flush(SURF);
    auto tex = g_pHyprRenderer->createTexture(SURF);
    cairo_destroy(CR);
    cairo_surface_destroy(SURF);
    return tex;
}

static SP<ITexture> tabTexture(const std::string& title, const std::string& icon, int w, int h, float scale, const CHyprColor& bg, const CHyprColor& fg,
                               const std::string& font, int fontSize, int weight, int pad, double flareL, double flareR, double tuckL, double tuckR, const CHyprColor& side,
                               int textH, bool closeBtn, bool closeHover, double iconAlpha = 1.0) {
    const std::string key = std::format("{}|{}|{}|{}|{}|{:x}|{:x}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{:x}", title, icon, w, h, scale, bg.getAsHex(), fg.getAsHex(), font,
                                        fontSize, weight, pad, g_cfg.slant->value(), g_cfg.radius->value(), g_cfg.maxWidth->value() * 1000 + g_cfg.iconSize->value(), flareL,
                                        flareR, textH, closeBtn, closeHover, tuckL, tuckR, side.getAsHex()) + std::format("|{:.3f}", iconAlpha);

    if (auto it = g_texCache.find(key); it != g_texCache.end() && it->second && it->second->ok())
        return it->second;

    if (g_texCache.size() > 256)
        g_texCache.clear();

    auto tex        = renderTab(title, icon, w, h, scale, bg, fg, font, fontSize, weight, pad, flareL, flareR, tuckL, tuckR, side, textH, closeBtn, closeHover, iconAlpha);
    g_texCache[key] = tex;
    return tex;
}

// the loading tab (a tab on its way, see pendingFor): the tab shape (left side tucked under the last tab, right
// side like every tab) cut into a row of slanted blocks that lean like the x block, with thin gaps between them.
// Only a wave of `lit` is drawn, running left to right: away from it the blocks are fully transparent.
// step/steps = where the wave is in its cycle.
static SP<ITexture> loadingTexture(int w, int h, float scale, double tuck, const CHyprColor& lit, int step, int steps) {
    static std::unordered_map<std::string, SP<ITexture>> cache;
    const std::string key = std::format("{}|{}|{}|{}|{:x}|{}|{}|{}", w, h, scale, tuck, lit.getAsHex(), step, g_cfg.slant->value(), g_cfg.radius->value());
    if (auto it = cache.find(key); it != cache.end() && it->second && it->second->ok())
        return it->second;
    if (cache.size() > 96)
        cache.clear();

    const auto SURF = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
    const auto CR   = cairo_create(SURF);
    cairo_save(CR);
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_paint(CR);
    cairo_restore(CR);
    cairo_set_antialias(CR, CAIRO_ANTIALIAS_BEST);

    const double S  = std::min<double>(g_cfg.slant->value() * scale, w / 3.0);
    const double K  = std::min<double>(g_cfg.radius->value() * scale, h / 2.0);
    const double dx = h > 0 ? S * K / h : 0;
    cairo_new_path(CR);
    cairo_move_to(CR, 0, h);
    cairo_line_to(CR, 0, 0);
    cairo_line_to(CR, w - S - K, 0);
    cairo_curve_to(CR, w - S, 0, w - S, 0, w - S + dx, K);
    cairo_line_to(CR, w, h);
    cairo_close_path(CR);
    cairo_clip(CR);

    // blocks: bottom edge P wide minus the gap, top edge the same, shifted left by the slant
    const double P    = (g_cfg.slant->value() + 6) * scale, GAP = 2 * scale;
    const double VIS  = w - tuck, WAVE = std::max(VIS * 0.3, P);
    const double XC   = tuck - WAVE + (VIS + 2 * WAVE) * step / std::max(1, steps); // the wave's centre
    for (double bx = tuck - P; bx < w + S; bx += P) {
        const double MID = bx + (P - GAP) / 2 - S / 2;
        const double T   = std::exp(-std::pow((MID - XC) / WAVE, 2));
        if (T < 0.01)
            continue;
        const auto C = CHyprColor{lit.r, lit.g, lit.b, lit.a * T};
        cairo_new_path(CR);
        cairo_move_to(CR, bx, h);
        cairo_line_to(CR, bx + P - GAP, h);
        cairo_line_to(CR, bx + P - GAP - S, 0);
        cairo_line_to(CR, bx - S, 0);
        cairo_close_path(CR);
        cairo_set_source_rgba(CR, C.r, C.g, C.b, C.a);
        cairo_fill(CR);
    }

    cairo_surface_flush(SURF);
    auto tex   = g_pHyprRenderer->createTexture(SURF);
    cache[key] = tex;
    cairo_destroy(CR);
    cairo_surface_destroy(SURF);
    return tex;
}

// the + tab: w/h texture size, tuck (scaled px) = the left part that runs on under the last tab, bg its fill.
// The + is cut out of it (CLEAR), so whatever is behind the strip shows through.
static SP<ITexture> plusTexture(int w, int h, float scale, double tuck, const CHyprColor& bg) {
    static std::unordered_map<std::string, SP<ITexture>> cache;
    const std::string key = std::format("{}|{}|{}|{}|{:x}|{}|{}", w, h, scale, tuck, bg.getAsHex(), g_cfg.slant->value(), g_cfg.radius->value());
    if (auto it = cache.find(key); it != cache.end() && it->second && it->second->ok())
        return it->second;
    if (cache.size() > 16)
        cache.clear();

    const auto SURF = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
    const auto CR   = cairo_create(SURF);
    cairo_save(CR);
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_paint(CR);
    cairo_restore(CR);
    cairo_set_antialias(CR, CAIRO_ANTIALIAS_BEST);

    // same right side as a tab (rounded corner + slant), straight left side hidden under the last tab
    const double S  = std::min<double>(g_cfg.slant->value() * scale, w / 3.0);
    const double K  = std::min<double>(g_cfg.radius->value() * scale, h / 2.0);
    const double dx = h > 0 ? S * K / h : 0;
    // left edge: the right side of the tab before it (slant + rounded corner), so the + has the same shape whether
    // a tab is on top of that edge or the see-through loading tab is (nothing of it hides underneath)
    cairo_new_path(CR);
    cairo_move_to(CR, tuck, h);
    cairo_line_to(CR, tuck - S + dx, K);
    cairo_curve_to(CR, tuck - S, 0, tuck - S, 0, tuck - S - K, 0);
    cairo_line_to(CR, w - S - K, 0);
    cairo_curve_to(CR, w - S, 0, w - S, 0, w - S + dx, K);
    cairo_line_to(CR, w, h);
    cairo_close_path(CR);
    cairo_set_source_rgba(CR, bg.r, bg.g, bg.b, bg.a);
    cairo_fill(CR);

    // centred in the visible part at mid height: between the last tab's slant and its own
    const double cx = (tuck + w - S) / 2.0, cy = h / 2.0, arm = h * 0.22;
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_set_line_width(CR, std::max(1.0, h / 14.0));
    cairo_set_line_cap(CR, CAIRO_LINE_CAP_ROUND);
    cairo_move_to(CR, cx - arm, cy);
    cairo_line_to(CR, cx + arm, cy);
    cairo_move_to(CR, cx, cy - arm);
    cairo_line_to(CR, cx, cy + arm);
    cairo_stroke(CR);

    cairo_surface_flush(SURF);
    auto tex   = g_pHyprRenderer->createTexture(SURF);
    cache[key] = tex;
    cairo_destroy(CR);
    cairo_surface_destroy(SURF);
    return tex;
}

// the full-screen button: a short tab at the strip's right end (rounded corner + slant on the left, straight
// right side flush with the window edge), filled with bg; the icon is cut out of it (CLEAR).
// Icon: not full screen, Lucide maximize-2; full screen, an arrow turned to `deg` (0 = up, clockwise; see below
// for which Lucide arrow) pointing back to the window's tile. deg < 0 = not full screen.
static SP<ITexture> fsTexture(int w, int size, float scale, const CHyprColor& bg, int deg) {
    static std::unordered_map<std::string, SP<ITexture>> cache;
    const std::string key = std::format("{}|{}|{}|{:x}|{}|{}|{}", w, size, scale, bg.getAsHex(), deg, g_cfg.slant->value(), g_cfg.radius->value());
    if (auto it = cache.find(key); it != cache.end() && it->second && it->second->ok())
        return it->second;
    if (cache.size() > 16)
        cache.clear();

    const int  h    = size;
    const auto SURF = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
    const auto CR   = cairo_create(SURF);
    cairo_save(CR);
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_paint(CR);
    cairo_restore(CR);
    cairo_set_antialias(CR, CAIRO_ANTIALIAS_BEST);

    const double S  = std::min<double>(g_cfg.slant->value() * scale, w / 3.0);
    const double K  = std::min<double>(g_cfg.radius->value() * scale, h / 2.0);
    const double dx = h > 0 ? S * K / h : 0;
    cairo_new_path(CR);
    cairo_move_to(CR, 0, h);
    cairo_line_to(CR, S - dx, K);
    cairo_curve_to(CR, S, 0, S, 0, S + K, 0);
    cairo_line_to(CR, w, 0);
    cairo_line_to(CR, w, h);
    cairo_close_path(CR);
    cairo_set_source_rgba(CR, bg.r, bg.g, bg.b, bg.a);
    cairo_fill(CR);

    // icon drawn in Lucide's 24-unit grid, ~45% of the tab height, centred in the visible part at mid height,
    // Straight up/down/left/right: Lucide arrow-right-to-line (→|), the bar on the side the window moves to.
    // Any other angle: Lucide arrow-down-right. Both are turned about their middle (12, 12) from the way they
    // are drawn (→| points right = 90°, arrow-down-right = 135°).
    const bool   STRAIGHT = deg >= 0 && deg % 90 == 0;
    const double cx = (S / 2.0 + w) / 2.0, cy = h / 2.0;
    const double k = size * 0.45 / 24.0;
    const double RAD = (deg - (STRAIGHT ? 90 : 135)) * M_PI / 180.0, CO = std::cos(RAD), SI = std::sin(RAD);
    auto line = [&](std::initializer_list<std::pair<double, double>> pts) {
        bool first = true;
        for (auto [x, y] : pts) {
            const double X = (x - 12) * k, Y = (y - 12) * k;
            first ? cairo_move_to(CR, cx + X * CO - Y * SI, cy + X * SI + Y * CO) : cairo_line_to(CR, cx + X * CO - Y * SI, cy + X * SI + Y * CO);
            first = false;
        }
    };
    if (deg < 0) {              // maximize-2
        const double RK = size * 0.45 / 24.0;
        auto         P  = [&](double x, double y) { return std::pair{cx + (x - 12) * RK, cy + (y - 12) * RK}; };
        for (auto pts : {std::vector<std::pair<double, double>>{{15, 3}, {21, 3}, {21, 9}}, {{9, 21}, {3, 21}, {3, 15}}, {{21, 3}, {14, 10}}, {{3, 21}, {10, 14}}}) {
            bool first = true;
            for (auto [x, y] : pts) {
                auto [X, Y] = P(x, y);
                first ? cairo_move_to(CR, X, Y) : cairo_line_to(CR, X, Y);
                first = false;
            }
        }
    } else if (STRAIGHT) {
        line({{3, 12}, {17, 12}});          // shaft
        line({{11, 6}, {17, 12}, {11, 18}}); // head
        line({{21, 5}, {21, 19}});          // the bar
    } else {
        line({{7, 7}, {17, 17}});           // shaft
        line({{17, 7}, {17, 17}, {7, 17}}); // head: its arms are the right and bottom edges of the square
    }
    cairo_set_line_width(CR, std::max(1.0, 2 * k));
    cairo_set_line_cap(CR, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_join(CR, CAIRO_LINE_JOIN_ROUND);
    cairo_set_operator(CR, CAIRO_OPERATOR_CLEAR);
    cairo_stroke(CR);

    cairo_surface_flush(SURF);
    auto tex   = g_pHyprRenderer->createTexture(SURF);
    cache[key] = tex;
    cairo_destroy(CR);
    cairo_surface_destroy(SURF);
    return tex;
}

// ---------------------------------------------------------------------------

// while full screen: where collapsing sends the window, as a compass angle in whole degrees (0 = up, clockwise),
// from the work area's middle back to its tile; straight up when the two middles meet (a lone window).
// -1 when not full screen (the expand icon doesn't turn). While full screen the layout target reports the full
// box, so each window's tile is remembered from the last frame it was drawn tiled.
static std::unordered_map<const void*, CBox> g_lastTile; // keyed by window pointer
static int fsArrowAngle(const PHLWINDOW& w, bool isFs) {
    if (!w || !w->layoutTarget() || !w->layoutTarget()->space())
        return isFs ? 0 : -1;
    if (!isFs) {
        if (g_lastTile.size() > 256)
            g_lastTile.clear();
        g_lastTile[w.get()] = w->layoutTarget()->position();
        return -1;
    }
    const auto IT = g_lastTile.find(w.get());
    if (IT == g_lastTile.end())
        return 0;
    const auto TILE = IT->second.middle();
    const auto FULL = w->layoutTarget()->space()->workArea().middle();
    const auto D    = TILE - FULL;
    if (D.size() < 2)
        return 0;
    return ((int)std::lround(std::atan2(D.x, -D.y) * 180.0 / M_PI) + 360) % 360;
}

static void hkDraw(CHyprGroupBarDecoration* self, CRenderContext& ctx, PHLMONITOR pMonitor, float const& a, const SWindowRenderPresentation& presentation) {
    static auto PSTACKED = CConfigValue<Config::INTEGER>("group:groupbar:stacked");

    if (!g_cfg.enabled->value() || *PSTACKED) {
        ((origDrawFn)g_drawHook->m_original)(self, ctx, pMonitor, a, presentation);
        return;
    }

    const int  N       = self->m_dwGroupMembers.size();
    const bool VISIBLE = self->visible();

    if (!self->m_bLastVisibilityStatus.has_value() || VISIBLE != *self->m_bLastVisibilityStatus) {
        g_pDecorationPositioner->repositionDeco(self);
        self->m_bLastVisibilityStatus = VISIBLE;
    }

    if (!VISIBLE || N == 0)
        return;

    const auto GROUP = self->m_window->grouping().group();
    if (!GROUP)
        return;

    static auto PHEIGHT                  = CConfigValue<Config::INTEGER>("group:groupbar:height");
    static auto PINDICATORGAP            = CConfigValue<Config::INTEGER>("group:groupbar:indicator_gap");
    static auto PINDICATORHEIGHT         = CConfigValue<Config::INTEGER>("group:groupbar:indicator_height");
    static auto POUTERGAP                = CConfigValue<Config::INTEGER>("group:groupbar:gaps_out");
    static auto PINNERGAP                = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");
    static auto PKEEPUPPERGAP            = CConfigValue<Config::INTEGER>("group:groupbar:keep_upper_gap");
    static auto PTEXTPADDING             = CConfigValue<Config::INTEGER>("group:groupbar:text_padding");
    static auto PFONTSIZE                = CConfigValue<Config::INTEGER>("group:groupbar:font_size");
    static auto PFONTFAMILY              = CConfigValue<std::string>("group:groupbar:font_family");
    static auto FALLBACKFONT             = CConfigValue<std::string>("misc:font_family");
    static auto PCOLACTIVE               = CConfigValue<Config::IComplexConfigValue>("group:groupbar:col.active");
    static auto PCOLINACTIVE             = CConfigValue<Config::IComplexConfigValue>("group:groupbar:col.inactive");
    static auto PCOLLOCKEDACTIVE         = CConfigValue<Config::IComplexConfigValue>("group:groupbar:col.locked_active");
    static auto PCOLLOCKEDINACTIVE       = CConfigValue<Config::IComplexConfigValue>("group:groupbar:col.locked_inactive");
    static auto PTEXTCOLORACTIVE         = CConfigValue<Config::INTEGER>("group:groupbar:text_color");
    static auto PTEXTCOLORINACTIVE       = CConfigValue<Config::INTEGER>("group:groupbar:text_color_inactive");
    static auto PTEXTCOLORLOCKEDACTIVE   = CConfigValue<Config::INTEGER>("group:groupbar:text_color_locked_active");
    static auto PTEXTCOLORLOCKEDINACTIVE = CConfigValue<Config::INTEGER>("group:groupbar:text_color_locked_inactive");
    static auto PWEIGHTACTIVE            = CConfigValue<Config::IComplexConfigValue>("group:groupbar:font_weight_active");
    static auto PWEIGHTINACTIVE          = CConfigValue<Config::IComplexConfigValue>("group:groupbar:font_weight_inactive");

    const auto  ASSIGNEDBOX  = self->assignedBoxGlobal(presentation);
    const auto  ONEBARHEIGHT = *POUTERGAP + *PINDICATORHEIGHT + *PINDICATORGAP + *PHEIGHT;
    const auto  DESIRED      = *POUTERGAP * (1 + *PKEEPUPPERGAP) + ONEBARHEIGHT + extraTop(self->m_window.lock());
    if (DESIRED != ASSIGNEDBOX.h)
        g_pDecorationPositioner->repositionDeco(self);

    // a floating window's bar: no + and no full-screen tab; its tab spans the whole width (x in the corner)
    const bool  FLOAT = self->m_window->isFloating();
    const bool  PLUS  = !FLOAT && !g_cfg.plusCommand->value().empty();
    const bool  PEND  = pendingFor(self->m_window.lock()); // a loading tab takes the slot after the last tab
    const float AREAW = ASSIGNEDBOX.w - (PLUS ? plusWidth() + PLUS_GAP : 0) - (FLOAT ? 0 : plusWidth()); // the right end holds the full-screen tab
    // a tab dragged over this strip: the tabs slide apart to open the slot it will land in
    std::vector<double> shifts;
    bool                sliding = false;
    const double        OPEN    = stripSlide(GROUP.get(), self->m_dwGroupMembers, shifts, sliding);
    const double        NV      = N + OPEN; // slots in use, the opening one included
    const float         slotW   = stripSlotWidth(self, NV + (PEND ? 1 : 0));
    if (sliding)
        g_pEventLoopManager->doLater([box = ASSIGNEDBOX] { g_pHyprRenderer->damageBox(box.copy().expand(2)); });

    // hit-testing in Hyprland's input code uses these
    self->m_barWidth  = slotW;
    // the loading tab's width (it grows) plus its gap: how far the + is pushed past the last tab
    const double LW    = PEND ? loadingWidth(slotW) : 0;
    const double LOADX = PEND ? LW + *PINNERGAP : 0;
    self->m_barHeight = ASSIGNEDBOX.h - *POUTERGAP * *PKEEPUPPERGAP;

    const bool  LOCKED = GROUP->locked() || Desktop::windowState()->groupsLocked();
    const auto* COLA   = sc<Config::CGradientValueData*>((LOCKED ? PCOLLOCKEDACTIVE : PCOLACTIVE).ptr());
    const auto* COLI   = sc<Config::CGradientValueData*>((LOCKED ? PCOLLOCKEDINACTIVE : PCOLINACTIVE).ptr());

    const CHyprColor TEXTA  = CHyprColor(*PTEXTCOLORACTIVE);
    const CHyprColor TEXTI  = *PTEXTCOLORINACTIVE == -1 ? TEXTA : CHyprColor(*PTEXTCOLORINACTIVE);
    const CHyprColor TEXTLA = *PTEXTCOLORLOCKEDACTIVE == -1 ? TEXTA : CHyprColor(*PTEXTCOLORLOCKEDACTIVE);
    const CHyprColor TEXTLI = *PTEXTCOLORLOCKEDINACTIVE == -1 ? TEXTI : CHyprColor(*PTEXTCOLORLOCKEDINACTIVE);

    const int        WEIGHTA = sc<Config::CFontWeightConfigValueData*>(PWEIGHTACTIVE.ptr())->m_value;
    const int        WEIGHTI = sc<Config::CFontWeightConfigValueData*>(PWEIGHTINACTIVE.ptr())->m_value;
    const auto       FONT    = *PFONTFAMILY != STRVAL_EMPTY ? *PFONTFAMILY : *FALLBACKFONT;

    if (std::ranges::find(g_barOwners, self->m_window) == g_barOwners.end()) {
        std::erase_if(g_barOwners, [](const auto& w) { return !w; });
        g_barOwners.emplace_back(self->m_window);
    }

    // hover state (global logical coords, same geometry as the input code)
    const Vector2D CURSOR    = g_pInputManager->getMouseCoordsInternal();
    const double   STRIPTOP  = ASSIGNEDBOX.y + ASSIGNEDBOX.h - *PHEIGHT;
    const bool     INSTRIP   = CURSOR.y >= STRIPTOP && CURSOR.y < ASSIGNEDBOX.y + ASSIGNEDBOX.h;
    int            hoverTab  = -1;
    bool           hoverX    = false;
    bool           hoverPlus = false;
    bool           hoverFs   = false;
    if (INSTRIP && !g_drag.active) {
        const double REL = CURSOR.x - ASSIGNEDBOX.x;
        if (REL >= 0) {
            const int IDX = (int)(REL / (slotW + *PINNERGAP));
            if (IDX < N && REL - IDX * (slotW + *PINNERGAP) <= slotW) {
                hoverTab       = IDX;
                const double LX = REL - IDX * (slotW + *PINNERGAP);
                hoverX          = slotW >= 90 && inCloseBlock(LX, CURSOR.y - STRIPTOP, slotW, *PHEIGHT, IDX + 1 < N && self->m_dwGroupMembers[IDX + 1].lock() == GROUP->current());
            }
        }
        const double PX = ASSIGNEDBOX.x + NV * (slotW + *PINNERGAP) + LOADX;
        hoverPlus       = hoverTab < 0 && CURSOR.x >= PX && CURSOR.x < PX + plusWidth();
        hoverFs         = CURSOR.x >= ASSIGNEDBOX.x + ASSIGNEDBOX.w - plusWidth() && CURSOR.x < ASSIGNEDBOX.x + ASSIGNEDBOX.w;
    }

    const auto       CURRENT = GROUP->current();
    const auto       FO      = presentation.floatingOffset;
    const float      SCALE   = pMonitor->m_scale;

    static auto PBORDERSIZE = CConfigValue<Config::INTEGER>("general:border_size");
    const bool  MERGE       = g_cfg.merge->value();
    const int   FLARE       = MERGE ? g_cfg.flare->value() : 0;
    const bool  FILLS       = !PLUS && !PEND && slotW * NV + *PINNERGAP * (NV - 1) >= AREAW - 1;

    // the + tab goes first: it sits under the stack, its left side tucked under the last tab
    if (PLUS) {
        const auto   SIDE  = CHyprColor{static_cast<uint64_t>(g_cfg.sideColor->value())};
        const auto   SIDEH = CHyprColor{static_cast<uint64_t>(g_cfg.sideHoverColor->value())};
        const double PT    = g_cfg.slant->value() + g_cfg.radius->value() + *PINNERGAP + 1;
        CBox         pbox  = {ASSIGNEDBOX.x + NV * (slotW + *PINNERGAP) + LOADX - PT - pMonitor->m_position.x + FO.x,
                              ASSIGNEDBOX.y + ASSIGNEDBOX.h - ONEBARHEIGHT - pMonitor->m_position.y + FO.y, plusWidth() + PT, (double)*PHEIGHT};
        pbox.scale(SCALE).round();
        auto tex = plusTexture((int)pbox.w, (int)pbox.h, SCALE, PT * SCALE, hoverPlus ? SIDEH : SIDE);
        if (!pbox.empty() && tex && tex->ok()) {
            CTexPassElement::SRenderData data;
            data.tex                   = tex;
            data.box                   = pbox;
            data.a                     = a;
            data.workspacePresentation = presentation;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(data)));
        }
    }

    // the loading tab: under the last tab, over the + tab; redrawn every frame while it waits
    if (PEND) {
        const auto   LIT  = CHyprColor{static_cast<uint64_t>(g_cfg.sideHoverColor->value())};
        const double LT   = g_cfg.slant->value() + g_cfg.radius->value() + *PINNERGAP + 1; // tucked under the last tab
        CBox         lbox = {ASSIGNEDBOX.x + NV * (slotW + *PINNERGAP) - LT - pMonitor->m_position.x + FO.x,
                             ASSIGNEDBOX.y + ASSIGNEDBOX.h - ONEBARHEIGHT - pMonitor->m_position.y + FO.y, LW + LT, (double)*PHEIGHT};
        lbox.scale(SCALE).round();
        constexpr int STEPS = 48, CYCLE_MS = 1200;
        const auto    MS    = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
        auto          tex   = loadingTexture((int)lbox.w, (int)lbox.h, SCALE, LT * SCALE, LIT, (int)(MS % CYCLE_MS * STEPS / CYCLE_MS), STEPS);
        if (!lbox.empty() && tex && tex->ok()) {
            CTexPassElement::SRenderData data;
            data.tex                   = tex;
            data.box                   = lbox;
            data.a                     = a;
            data.workspacePresentation = presentation;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(data)));
        }
        // ask for the next frame (and one more after the wait ends, which draws the strip without it)
        g_pEventLoopManager->doLater([box = ASSIGNEDBOX] { g_pHyprRenderer->damageBox(box.copy().expand(2)); });
    }

    double activeL = -1, activeR = -1; // the active tab's outer edges (monitor-local logical px), for the top line
    // stacked tabs: inactive tabs are drawn right to left, so each one sits on top of the tab to its
    // right, whose left side runs on under it ("tuck") instead of slanting down to the strip. The
    // active tab is drawn last, on top of both neighbours (the one to its left tucks its right side under it).
    const double TUCK  = g_cfg.slant->value() + g_cfg.radius->value() + *PINNERGAP + 1;
    const auto   SIDE  = CHyprColor{static_cast<uint64_t>(g_cfg.sideColor->value())};
    for (int pass = 0; pass < 2; ++pass) {
        for (int j = N - 1; j >= 0; --j) {
            const int  i      = pass == 0 ? j : N - 1 - j;
            const auto MEMBER = self->m_dwGroupMembers[i].lock();
            if (!MEMBER || COLA->m_colors.empty() || COLI->m_colors.empty())
                continue;

            // the group's visible tab looks active (like Chrome); focus is shown by the window border
            const bool ACTIVE = MEMBER == CURRENT;
            if (ACTIVE != (pass == 1))
                continue;

            // active tab: flares on both sides (none where it would stick out past the window edge)
            // and extends down over the window's top border so it merges into the window
            const double FL   = ACTIVE && i > 0 ? FLARE : 0;
            const double FR   = ACTIVE && !(FILLS && i == N - 1) ? FLARE : 0;
            const double DOWN = ACTIVE && MERGE ? *PBORDERSIZE : 0;
            const auto   NEXT = i + 1 < N ? self->m_dwGroupMembers[i + 1].lock() : nullptr;
            // no tuck across the opening slot: there is no neighbour there to run on under
            const double TL   = !ACTIVE && i > 0 && shifts[i] - shifts[i - 1] < 0.5 ? TUCK : 0;
            const double TR   = !ACTIVE && NEXT && NEXT == CURRENT && shifts[i + 1] - shifts[i] < 0.5 ? TUCK : 0;

            CBox rect = {ASSIGNEDBOX.x + (i + shifts[i]) * (slotW + *PINNERGAP) - FL - TL - pMonitor->m_position.x + FO.x,
                         ASSIGNEDBOX.y + ASSIGNEDBOX.h - ONEBARHEIGHT - pMonitor->m_position.y + FO.y, slotW + FL + FR + TL + TR, (double)*PHEIGHT + DOWN};
            if (ACTIVE) { // where the tab's sides meet the window (the feet's thin tips are covered by the line)
                activeL = rect.x + FL;
                activeR = rect.x + rect.w - FR;
            }
            rect.scale(SCALE).round();
            if (rect.empty())
                continue;

            const bool       HOVERED = i == hoverTab;
            // a hovered inactive tab takes the theme's hover colour and full-strength text
            const bool       LIT     = ACTIVE || HOVERED;
            const CHyprColor BG      = ACTIVE ? COLA->m_colors[0] : (HOVERED ? CHyprColor{static_cast<uint64_t>(g_cfg.hoverColor->value())} : COLI->m_colors[0]);
            const CHyprColor FG      = LOCKED ? (LIT ? TEXTLA : TEXTLI) : (LIT ? TEXTA : TEXTI);
            // greyscale app icons fade as much as the title does: the dim text's distance from the tab colour
            // over the full text's distance (so it follows every theme without a token of its own)
            const auto       LUM     = [](const CHyprColor& c) { return 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b; };
            const double     FULL    = std::abs(LUM(LOCKED ? TEXTLA : TEXTA) - LUM(BG));
            const double     ICONA   = LIT || FULL <= 0 ? 1.0 : std::clamp(std::abs(LUM(FG) - LUM(BG)) / FULL, 0.25, 1.0);
            // the block around the x lights up as a whole while the x is hovered
            const CHyprColor SIDEC   = HOVERED && hoverX ? CHyprColor{static_cast<uint64_t>(g_cfg.sideHoverColor->value())} : SIDE;

            auto tex = tabTexture(tabTitle(MEMBER), iconFor(MEMBER->metadata().appID()), (int)rect.w, (int)rect.h, SCALE, BG, FG, FONT, *PFONTSIZE, ACTIVE ? WEIGHTA : WEIGHTI, *PTEXTPADDING,
                                  FL * SCALE, FR * SCALE, TL * SCALE, TR * SCALE, SIDEC, (int)std::round(*PHEIGHT * SCALE), slotW >= 90, HOVERED && hoverX, ICONA);
            if (!tex || !tex->ok())
                continue;

            CTexPassElement::SRenderData data;
            data.tex                   = tex;
            data.box                   = rect;
            data.a                     = a;
            data.workspacePresentation = presentation;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(data)));
        }
    }

    const auto SIDEBAR = sidebarOf(self->m_window.lock()); // this terminal's sidebar: its full-screen button is drawn there
    const auto ANCHOR  = sidebarAnchor(self->m_window.lock()); // this sidebar window's terminal
    // one full-screen button for the terminal and its sidebar: at the far right of the sidebar's upper row
    if (!SIDEBAR && !ANCHOR && !FLOAT) {
        CBox fbox = {ASSIGNEDBOX.x + ASSIGNEDBOX.w - plusWidth() - pMonitor->m_position.x + FO.x, ASSIGNEDBOX.y + ASSIGNEDBOX.h - ONEBARHEIGHT - pMonitor->m_position.y + FO.y,
                     plusWidth(), (double)*PHEIGHT};
        fbox.scale(SCALE).round();
        const bool ISFS = CURRENT && Fullscreen::controller()->getFullscreenModes(CURRENT).internal != Fullscreen::FSMODE_NONE;
        // lit while hovered, like the x block and the + tab; while full screen it stays pressed, so it reads as a toggle
        const auto FSBG = CHyprColor{static_cast<uint64_t>((hoverFs ? g_cfg.sideHoverColor : ISFS ? g_cfg.pressedColor : g_cfg.sideColor)->value())};
        auto       tex  = fsTexture((int)fbox.w, (int)fbox.h, SCALE, FSBG, fsArrowAngle(CURRENT, ISFS));
        if (!fbox.empty() && tex && tex->ok()) {
            CTexPassElement::SRenderData data;
            data.tex                   = tex;
            data.box                   = fbox;
            data.a                     = a;
            data.workspacePresentation = presentation;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(data)));
        }
    }

    // a line along the window's top edge, from the active tab out to both sides of the window
    // (over the top border, under nothing: tabs, + and full-screen tab are already drawn)
    const auto TOPC = CHyprColor{static_cast<uint64_t>(g_cfg.sideColor->value())};
    if (TOPC.a > 0 && activeL >= 0) {
        const double Y  = ASSIGNEDBOX.y + ASSIGNEDBOX.h - ONEBARHEIGHT + *PHEIGHT - pMonitor->m_position.y + FO.y;
        const double WL = ASSIGNEDBOX.x - pMonitor->m_position.x + FO.x, WR = WL + ASSIGNEDBOX.w;
        const double TH = std::max<int64_t>(1, *PBORDERSIZE);
        for (auto [l, r] : {std::pair{WL, activeL}, std::pair{activeR, WR}}) {
            CBox line = {l, Y, r - l, TH};
            line.scale(SCALE).round();
            if (line.w <= 0 || line.empty())
                continue;
            CRectPassElement::SRectData d;
            d.color = TOPC;
            d.box   = line;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CRectPassElement>(d));
        }
    }

    // a sidebar window: the row above its tabs is the terminal's strip carrying on: its top line all the way across
    // and, at the far right, the terminal's full-screen button
    if (ANCHOR) {
        const double ROWY = ASSIGNEDBOX.y + ASSIGNEDBOX.h - 2 * ONEBARHEIGHT - pMonitor->m_position.y + FO.y;
        const double WL   = ASSIGNEDBOX.x - pMonitor->m_position.x + FO.x;
        if (TOPC.a > 0) {
            CBox line = {WL, ROWY + *PHEIGHT, ASSIGNEDBOX.w, (double)std::max<int64_t>(1, *PBORDERSIZE)};
            line.scale(SCALE).round();
            if (!line.empty()) {
                CRectPassElement::SRectData d;
                d.color = TOPC;
                d.box   = line;
                g_pHyprRenderer->addPassElement(ctx, makeUnique<CRectPassElement>(d));
            }
        }
        const auto AG   = ANCHOR->grouping().group();
        const auto ACUR = AG ? AG->current() : ANCHOR;
        const bool AFS  = ACUR && Fullscreen::controller()->getFullscreenModes(ACUR).internal != Fullscreen::FSMODE_NONE;
        const bool HOV  = sidebarFsBoxGlobal(self).containsPoint(CURSOR);
        CBox       fbox = {WL + ASSIGNEDBOX.w - plusWidth(), ROWY, plusWidth(), (double)*PHEIGHT};
        fbox.scale(SCALE).round();
        const auto FSBG = CHyprColor{static_cast<uint64_t>((HOV ? g_cfg.sideHoverColor : AFS ? g_cfg.pressedColor : g_cfg.sideColor)->value())};
        auto       tex  = fsTexture((int)fbox.w, (int)fbox.h, SCALE, FSBG, fsArrowAngle(ACUR, AFS));
        if (!fbox.empty() && tex && tex->ok()) {
            CTexPassElement::SRenderData data;
            data.tex                   = tex;
            data.box                   = fbox;
            data.a                     = a;
            data.workspacePresentation = presentation;
            g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(data)));
        }
    }
}

static bool hkInput(CHyprGroupBarDecoration* self, const eInputType type, const Vector2D& coords, std::any data) {
    static auto PSTACKED  = CConfigValue<Config::INTEGER>("group:groupbar:stacked");
    static auto PINNERGAP = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");

    // a tab dropped on the strip whose slot is open: land it in that slot. Hyprland inserts after the tab whose
    // centre is left of the drop point, so hand it a point that picks the open slot.
    if (type == INPUT_TYPE_DRAG_END && g_drag.active && g_drag.gapIdx >= 0 && !*PSTACKED) {
        const auto GROUP = self->m_window->grouping().group();
        if (GROUP && GROUP.get() == g_drag.gapGroup) {
            const auto BOX = self->assignedBoxGlobal();
            Vector2D   at  = coords;
            at.x = g_drag.gapIdx == 0 ? BOX.x - 1 : BOX.x + self->m_barWidth / 2 + (g_drag.gapIdx - 0.5) * (self->m_barWidth + *PINNERGAP);
            const bool r = ((origInputFn)g_inputHook->m_original)(self, type, at, std::move(data));
            if (r) // the tab now fills the slot that was open: the strip is already where it should be
                g_slide.erase(GROUP.get());
            return r;
        }
    }

    if (g_cfg.enabled->value() && !*PSTACKED && (type == INPUT_TYPE_DRAG_START || type == INPUT_TYPE_BUTTON)) {
        const auto GROUP = self->m_window->grouping().group();
        if (!GROUP)
            return false;

        // a sidebar window's upper row: the terminal's strip carrying on (its full-screen button; the rest is inert)
        if (const auto ANCHOR = sidebarAnchor(self->m_window.lock())) {
            const auto BOX = self->assignedBoxGlobal();
            if (coords.y < BOX.y + BOX.h - oneBarHeight()) {
                if (type == INPUT_TYPE_BUTTON && sidebarFsBoxGlobal(self).containsPoint(coords)) {
                    const auto E = std::any_cast<const IPointer::SButtonEvent&>(data);
                    if (E.state == WL_POINTER_BUTTON_STATE_PRESSED && E.button == 272) {
                        const auto AG = ANCHOR->grouping().group();
                        const auto W  = AG ? AG->current() : ANCHOR;
                        Desktop::focusState()->rawWindowFocus(W, Desktop::FOCUS_REASON_CLICK);
                        toggleFullscreen(W);
                    }
                }
                return true;
            }
        }

        const bool FLOAT = self->m_window->isFloating();
        if (!FLOAT && !sidebarOf(self->m_window.lock()) && !sidebarAnchor(self->m_window.lock()) && fsBoxGlobal(self).containsPoint(coords)) {
            if (type == INPUT_TYPE_BUTTON) {
                const auto E = std::any_cast<const IPointer::SButtonEvent&>(data);
                if (E.state == WL_POINTER_BUTTON_STATE_PRESSED && E.button == 272) {
                    const auto W = GROUP->current();
                    Desktop::focusState()->rawWindowFocus(W, Desktop::FOCUS_REASON_CLICK);
                    toggleFullscreen(W);
                }
            }
            return true;
        }

        // a loading tab (growing) sits between the last tab and the +
        const double LX = pendingFor(self->m_window.lock()) ? loadingWidth(self->m_barWidth) + *PINNERGAP : 0;
        if (!FLOAT && !g_cfg.plusCommand->value().empty() && plusBoxGlobal(self, GROUP->size(), LX).containsPoint(coords)) {
            if (type == INPUT_TYPE_BUTTON) {
                const auto E = std::any_cast<const IPointer::SButtonEvent&>(data);
                if (E.state == WL_POINTER_BUTTON_STATE_PRESSED && E.button == 272) {
                    const auto PB  = plusBoxGlobal(self, GROUP->size(), LX);
                    const auto MON = self->m_window->m_monitor.lock();
                    const auto MP  = MON ? MON->m_position : Vector2D{};
                    const auto CUR = GROUP->current();
                    Config::Supplementary::executor()->spawn(std::format("{} 0x{:x} {} {}", g_cfg.plusCommand->value(), (uintptr_t)CUR.get(), (int)(PB.x - MP.x),
                                                                         (int)(PB.y + PB.h - MP.y)));
                }
            }
            return true;
        }

        const float REL = coords.x - self->assignedBoxGlobal().x;
        const int   IDX = self->m_barWidth > 0 ? (int)(REL / (self->m_barWidth + *PINNERGAP)) : 0;

        // x button on a tab: close that window
        if (IDX >= 0 && IDX < (int)GROUP->size() && self->m_barWidth >= 90) {
            static auto PHEIGHT = CConfigValue<Config::INTEGER>("group:groupbar:height");
            const auto  BOX     = self->assignedBoxGlobal();
            const float LX      = REL - IDX * (self->m_barWidth + *PINNERGAP);
            if (inCloseBlock(LX, coords.y - (BOX.y + BOX.h - *PHEIGHT), self->m_barWidth, *PHEIGHT, GROUP->fromIndex(IDX + 1) == GROUP->current())) {
                if (type == INPUT_TYPE_BUTTON) {
                    const auto E = std::any_cast<const IPointer::SButtonEvent&>(data);
                    if (E.state == WL_POINTER_BUTTON_STATE_PRESSED && E.button == 272) {
                        if (const auto W = GROUP->fromIndex(IDX))
                            W->sendClose();
                    }
                }
                return true;
            }
        }

        // empty strip space past the last tab: don't let Hyprland try to drag/select a tab that isn't there
        if (IDX < 0 || IDX >= (int)GROUP->size()) {
            if (type == INPUT_TYPE_DRAG_START)
                return false;
            if (!Desktop::focusState()->isWindowActive(self->m_window.lock()))
                Desktop::focusState()->rawWindowFocus(self->m_window.lock(), Desktop::FOCUS_REASON_CLICK);
            return true;
        }
    }

    if (g_cfg.enabled->value() && type == INPUT_TYPE_BUTTON) {
        const auto E = std::any_cast<const IPointer::SButtonEvent&>(data);
        if (E.button == 272 && E.state == WL_POINTER_BUTTON_STATE_PRESSED && !g_pInputManager->getModsFromAllKBs())
            g_tabPress = {true, self->m_window, coords};
    }

    return ((origInputFn)g_inputHook->m_original)(self, type, coords, std::move(data));
}

// called on mouse move: turn an armed tab press into Hyprland's native tab drag
static void tabDragMove(const Vector2D& C) {
    if (!g_tabPress.armed || C.distance(g_tabPress.pressPos) < TAB_DRAG_THRESHOLD)
        return;
    g_tabPress.armed = false;

    const auto W = g_tabPress.owner.lock();
    if (!W || !validMapped(W) || g_layoutManager->dragController()->target() || Fullscreen::controller()->isFullscreen(W))
        return;
    const auto GROUP = W->grouping().group();
    if (!GROUP)
        return;

    static auto PHEIGHT   = CConfigValue<Config::INTEGER>("group:groupbar:height");
    static auto PINNERGAP = CConfigValue<Config::INTEGER>("group:groupbar:gaps_in");
    const auto  DECO      = W->presentation().decoration(DECORATION_GROUPBAR);
    auto*       GB        = DECO ? sc<CHyprGroupBarDecoration*>(DECO.get()) : nullptr;
    if (!GB)
        return;

    // where in the pressed tab the cursor grabbed it, so the chip keeps that offset
    const auto  BOX    = GB->assignedBoxGlobal();
    const float SLOT   = GB->m_barWidth + *PINNERGAP;
    const int   IDX    = std::clamp((int)((g_tabPress.pressPos.x - BOX.x) / SLOT), 0, (int)GROUP->size() - 1);
    const auto  ORIGIN = Vector2D{BOX.x + IDX * SLOT, BOX.y + BOX.h - *PHEIGHT};
    const auto  OFFSET = g_tabPress.pressPos - ORIGIN;
    const auto  WIDTH  = (double)GB->m_barWidth;

    if (GROUP->size() > 1) {
        // tear the pressed tab out of its group and drag it (Hyprland's own groupbar drag). Its slot stays open
        // (the strip starts with the gap where the tab was), so the other tabs don't jump when it leaves.
        auto& S = g_slide[GROUP.get()];
        S       = {};
        S.open  = 1;
        S.last  = std::chrono::steady_clock::now();
        for (size_t i = IDX + 1; i < GROUP->size(); ++i)
            S.shift[GROUP->fromIndex(i).get()] = 1;
        ((origInputFn)g_inputHook->m_original)(GB, INPUT_TYPE_DRAG_START, g_tabPress.pressPos, std::any{});
    } else {
        // single tab: drag the whole window. Ask whether it floats BEFORE the drag starts: Hyprland floats a dragged
        // tiled window for the length of the drag, so asking after made every single-tab drag skip the chip (and the
        // drop into another group).
        const bool WASFLOATING = W->isFloating();
        g_layoutManager->beginDragTarget(W->layoutTarget(), MBIND_MOVE);
        // a floating window just moves, seen as itself (no tab chip in its place)
        if (WASFLOATING)
            return;
    }

    if (const auto T = g_layoutManager->dragController()->target())
        startDrag(T->window(), OFFSET, WIDTH);
}

// ---------------------------------------------------------------------------

static bool shouldGroup(const PHLWINDOW& w) {
    if (!w || !validMapped(w) || w->isHidden() || w->grouping().group() || !w->m_workspace)
        return false;
    if (w->isFloating() && !floatingBar(w))
        return false;
    if (w->grouping().rules() & Desktop::View::GROUP_DENY)
        return false;
    if (Fullscreen::controller()->isFullscreen(w))
        return false;
    return true;
}

static void ensureAllGrouped() {
    if (g_shuttingDown || !g_cfg.enabled->value() || !g_cfg.alwaysTabs->value())
        return;
    // never regroup mid-drag; the dragEnd hook runs us again once the drop is done
    if (g_layoutManager && g_layoutManager->dragController() && g_layoutManager->dragController()->target())
        return;
    std::vector<PHLWINDOW> todo;
    for (auto& w : Desktop::windowState()->windows()) {
        if (shouldGroup(w))
            todo.push_back(w);
    }
    for (auto& w : todo) {
        if (shouldGroup(w))
            Desktop::View::CGroup::create({PHLWINDOWREF{w}});
    }
}

static void ensureAllGroupedLater() {
    if (g_shuttingDown || (g_pCompositor && g_pCompositor->m_isShuttingDown))
        return;
    g_pEventLoopManager->doLater([] { ensureAllGrouped(); });
}

static void onWindowOpen(PHLWINDOW w) {
    const auto TARGET = g_pending.target.lock();
    if (TARGET && TARGET != w && std::chrono::steady_clock::now() < g_pending.deadline && validMapped(TARGET) && !w->isFloating()) {
        g_pending.target.reset();
        if (!TARGET->grouping().group())
            Desktop::View::CGroup::create({PHLWINDOWREF{TARGET}});
        const auto GROUP = TARGET->grouping().group();
        if (GROUP && w->grouping().canBeGroupedInto(GROUP)) {
            GROUP->add(w);
            Desktop::focusState()->fullWindowFocus(w, Desktop::FOCUS_REASON_DESKTOP_STATE_CHANGE);
        }
    }
    ensureAllGroupedLater();
}

static bool hkDragEnd(void* self) {
    const bool r = ((origDragEndFn)g_dragEndHook->m_original)(self);
    finishDrag();
    ensureAllGroupedLater();
    return r;
}

// hl.plugin.hyprtabs.open_in(window, cmd): run cmd; its first window opens as a tab in window's group
static int luaOpenIn(lua_State* L) {
    const auto W   = Config::Lua::Bindings::Internal::windowFromLuaSelectorOrObject(L, 1, "hl.plugin.hyprtabs.open_in");
    const char* CMD = luaL_checkstring(L, 2);
    if (W) {
        g_pending.target   = W;
        g_pending.start    = std::chrono::steady_clock::now();
        g_pending.deadline = g_pending.start + std::chrono::seconds(10);
        g_pHyprRenderer->damageWindow(W); // starts the loading tab
    }
    Config::Supplementary::executor()->spawn(std::string{CMD});
    return 0;
}


// ---------------------------------------------------------------------------
// Resize handles: with no gaps between windows, the strip around each shared
// edge acts as a grab handle. It highlights on hover; pressing starts
// Hyprland's normal resize drag.

static struct {
    bool         active = false;
    PHLWINDOWREF win;     // window whose edge is grabbed (left / top one)
    CBox         line;    // highlight, global logical coords
    bool         vertical = true;
    bool         dragging = false;
} g_handle;

static std::optional<decltype(g_handle)> findHandle(const Vector2D& C) {
    const int HS = g_cfg.handleSize->value();
    if (HS <= 0)
        return std::nullopt;
    const auto MON = Desktop::focusState()->monitor();
    if (!MON || !MON->m_activeWorkspace)
        return std::nullopt;

    std::vector<std::pair<PHLWINDOW, CBox>> tiles;
    for (auto& w : Desktop::windowState()->windows()) {
        if (!validMapped(w) || w->isHidden() || w->isFloating() || w->m_workspace != MON->m_activeWorkspace || Fullscreen::controller()->isFullscreen(w))
            continue;
        tiles.emplace_back(w, w->layoutTarget()->position());
    }

    for (auto& [a, A] : tiles) {
        for (auto& [b, B] : tiles) {
            if (a == b)
                continue;
            // a | b  (vertical boundary)
            if (std::abs((A.x + A.w) - B.x) <= 3) {
                const double top = std::max(A.y, B.y), bot = std::min(A.y + A.h, B.y + B.h);
                const double X   = (A.x + A.w + B.x) / 2.0;
                if (bot - top > 10 && std::abs(C.x - X) <= HS && C.y >= top && C.y <= bot)
                    return decltype(g_handle){true, a, CBox{X - 1.5, A.y, 3, A.h}, true, false};
            }
            // a over b  (horizontal boundary)
            if (std::abs((A.y + A.h) - B.y) <= 3) {
                const double l = std::max(A.x, B.x), r = std::min(A.x + A.w, B.x + B.w);
                const double Y = (A.y + A.h + B.y) / 2.0;
                if (r - l > 10 && std::abs(C.y - Y) <= HS && C.x >= l && C.x <= r)
                    return decltype(g_handle){true, a, CBox{A.x, Y - 1.5, A.w, 3}, false, false};
            }
        }
    }
    return std::nullopt;
}

static void setHandle(std::optional<decltype(g_handle)> h) {
    const bool WAS = g_handle.active;
    const CBox OLD = g_handle.line;
    if (h) {
        const bool KEEPDRAG = g_handle.dragging;
        g_handle            = *h;
        g_handle.dragging   = KEEPDRAG;
    } else
        g_handle = {};

    if (WAS)
        g_pHyprRenderer->damageBox(OLD.copy().expand(2));
    if (g_handle.active)
        g_pHyprRenderer->damageBox(g_handle.line.copy().expand(2));

    if (g_handle.active)
        Pointer::Cursor::overrideController->setOverride(g_handle.vertical ? "ew-resize" : "ns-resize", Pointer::Cursor::CURSOR_OVERRIDE_SPECIAL_ACTION);
    else if (WAS)
        Pointer::Cursor::overrideController->unsetOverride(Pointer::Cursor::CURSOR_OVERRIDE_SPECIAL_ACTION);
}

static void handleMouseMove() {
    const Vector2D C = g_pInputManager->getMouseCoordsInternal();
    const auto& DC = g_layoutManager->dragController();
    if (g_handle.dragging) {
        if (!DC->target()) {
            g_handle.dragging = false; // resize finished
        } else {
            setHandle(findHandle(C).value_or(g_handle)); // follow the moving edge
            return;
        }
    }
    if (DC->target()) { // some other drag (moving a window/tab)
        if (g_handle.active)
            setHandle(std::nullopt);
        return;
    }
    setHandle(findHandle(C));
}

static void handleMouseButton(const IPointer::SButtonEvent& e, Event::SCallbackInfo& info) {
    if (!g_handle.active || e.button != 272 || e.state != WL_POINTER_BUTTON_STATE_PRESSED)
        return;
    if (g_pInputManager->getModsFromAllKBs()) // SUPER+drag etc. keep their meaning
        return;
    const auto W = g_handle.win.lock();
    if (!W || g_layoutManager->dragController()->target())
        return;
    info.cancelled    = true;
    g_handle.dragging = true;
    g_layoutManager->beginDragTarget(W->layoutTarget(), MBIND_RESIZE);
}

static void renderDrag(const Event::SRenderStageEvent& ev) {
    if (!g_drag.active || !ev.context || !ev.monitor)
        return;
    static auto PCOLACTIVE       = CConfigValue<Config::IComplexConfigValue>("group:groupbar:col.active");
    static auto PTEXTCOLORACTIVE = CConfigValue<Config::INTEGER>("group:groupbar:text_color");
    static auto PFONTSIZE        = CConfigValue<Config::INTEGER>("group:groupbar:font_size");
    static auto PFONTFAMILY      = CConfigValue<std::string>("group:groupbar:font_family");
    static auto PTEXTPADDING     = CConfigValue<Config::INTEGER>("group:groupbar:text_padding");
    static auto PWEIGHTACTIVE    = CConfigValue<Config::IComplexConfigValue>("group:groupbar:font_weight_active");
    auto&       ctx              = ev.context->get();
    const auto  MON              = ev.monitor;
    const auto  local            = [&](CBox b) { return b.translate(-MON->m_position).scale(MON->m_scale).round(); };
    const auto  HANDLECOL        = CHyprColor{static_cast<uint64_t>(g_cfg.handleColor->value())};

    if (!g_drag.tint.empty()) {
        CRectPassElement::SRectData d;
        d.color = HANDLECOL;
        d.color.a *= 0.18;
        d.box = local(g_drag.tint);
        g_pHyprRenderer->addPassElement(ctx, makeUnique<CRectPassElement>(d));
    }
    if (!g_drag.ghost.empty()) {
        const auto* COLA = sc<Config::CGradientValueData*>(PCOLACTIVE.ptr());
        if (COLA->m_colors.empty())
            return;
        const CBox BOX = local(g_drag.ghost);
        auto       tex = tabTexture(g_drag.title, iconFor(g_drag.appID), (int)BOX.w, (int)BOX.h, MON->m_scale, COLA->m_colors[0], CHyprColor(*PTEXTCOLORACTIVE), *PFONTFAMILY, *PFONTSIZE,
                                    sc<Config::CFontWeightConfigValueData*>(PWEIGHTACTIVE.ptr())->m_value, *PTEXTPADDING, 0, 0, 0, 0, CHyprColor{0, 0, 0, 0}, (int)BOX.h, false, false);
        if (!tex || !tex->ok())
            return;
        CTexPassElement::SRenderData d;
        d.tex = tex;
        d.box = BOX;
        d.a   = 0.95F;
        g_pHyprRenderer->addPassElement(ctx, makeUnique<CTexPassElement>(std::move(d)));
    }
}

static void handleRender(const Event::SRenderStageEvent& ev) {
    if (ev.stage == RENDER_LAST_MOMENT)
        renderDrag(ev);
    if (ev.stage != RENDER_POST_WINDOWS || !g_handle.active || !ev.context || !ev.monitor)
        return;
    CBox box = g_handle.line.copy().translate(-ev.monitor->m_position).scale(ev.monitor->m_scale).round();
    if (box.empty())
        return;
    CRectPassElement::SRectData data;
    data.color = CHyprColor{static_cast<uint64_t>(g_cfg.handleColor->value())};
    data.box   = box;
    g_pHyprRenderer->addPassElement(ev.context->get(), makeUnique<CRectPassElement>(data));
}

// ---------------------------------------------------------------------------

static void* findMember(const std::string& fn, const std::string& qualified) {
    for (auto& m : HyprlandAPI::findFunctionsByName(PHANDLE, fn)) {
        if (m.demangled.contains(qualified))
            return m.address;
    }
    return nullptr;
}

static void fail(const std::string& why) {
    HyprlandAPI::addNotification(PHANDLE, "[hyprtabs] " + why, CHyprColor{1.0, 0.2, 0.2, 1.0}, 8000);
    throw std::runtime_error("[hyprtabs] " + why);
}

APICALL EXPORT PLUGIN_DESCRIPTION_INFO PLUGIN_INIT(HANDLE handle) {
    PHANDLE = handle;

    if (std::string{__hyprland_api_get_hash()} != std::string{__hyprland_api_get_client_hash()})
        fail("version mismatch: rebuild the plugin against the running Hyprland");

    g_cfg.enabled  = makeShared<Config::Values::CBoolValue>("plugin:hyprtabs:enabled", "Draw group tabs as trapezoids", true);
    g_cfg.slant    = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:slant", "Horizontal slant of each tab side in px", 10);
    g_cfg.maxWidth = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:max_width", "Maximum tab width in px (0 = fill)", 220);
    g_cfg.radius   = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:radius", "Top corner softening in px", 6);
    g_cfg.merge    = makeShared<Config::Values::CBoolValue>("plugin:hyprtabs:merge", "Active tab merges into the window (covers its top border, adds flares)", true);
    g_cfg.flare    = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:flare", "Size of the curved flares at the active tab's bottom corners", 6);
    g_cfg.alwaysTabs  = makeShared<Config::Values::CBoolValue>("plugin:hyprtabs:always_tabs", "Every tiled window gets a tab strip", true);
    g_cfg.floatingBar = makeShared<Config::Values::CBoolValue>("plugin:hyprtabs:floating_bar",
                                                               "Floating windows get a bar too: drag to move, x to close (not tiny or no-focus windows, or tag nobar)", true);
    g_cfg.plusCommand = makeShared<Config::Values::CStringValue>("plugin:hyprtabs:plus_command",
                                                                 "Run when + is clicked, with args: <window address> <x> <y> (empty hides +)", "");
    g_cfg.handleSize  = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:handle_size", "Half-width of the resize handle between windows (0 = off)", 5);
    g_cfg.handleColor = makeShared<Config::Values::CColorValue>("plugin:hyprtabs:handle_color", "Resize handle highlight colour", 0xff71717a);
    g_cfg.sideColor   = makeShared<Config::Values::CColorValue>("plugin:hyprtabs:side_color", "Fill of the slanted block around the x at each tab's right end (0 = none)", 0xff26262a);
    g_cfg.sideHoverColor = makeShared<Config::Values::CColorValue>("plugin:hyprtabs:side_hover_color", "Fill of that block while the x is hovered", 0xff3f3f46);
    g_cfg.hoverColor  = makeShared<Config::Values::CColorValue>("plugin:hyprtabs:hover_color", "Background of a hovered inactive tab", 0xff26262a);
    g_cfg.pressedColor = makeShared<Config::Values::CColorValue>("plugin:hyprtabs:pressed_color", "Fill of the full-screen tab while its window is full screen", 0xff2f2f34);
    g_cfg.iconCommand = makeShared<Config::Values::CStringValue>("plugin:hyprtabs:icon_command",
                                                                 "App icon finder: run as <cmd> <class> <out.png> <px> (empty = no icons)", "");
    g_cfg.iconSize    = makeShared<Config::Values::CIntValue>("plugin:hyprtabs:icon_size", "App icon size on tabs in px (0 = none)", 16);
    g_cfg.titleMap    = makeShared<Config::Values::CStringValue>("plugin:hyprtabs:title_map",
                                                                 "Fixed tab names by window class: class=Name,class2=Name2", "");
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.titleMap);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.iconCommand);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.iconSize);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.handleSize);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.handleColor);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.sideColor);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.sideHoverColor);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.hoverColor);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.pressedColor);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.alwaysTabs);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.floatingBar);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.plusCommand);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.enabled);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.merge);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.flare);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.slant);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.maxWidth);
    HyprlandAPI::addConfigValueV2(PHANDLE, g_cfg.radius);

    void* drawAddr  = findMember("draw", "CHyprGroupBarDecoration::draw");
    void* inputAddr = findMember("onInputOnDeco", "CHyprGroupBarDecoration::onInputOnDeco");
    if (!drawAddr || !inputAddr)
        fail("could not find groupbar functions to hook");

    g_drawHook  = HyprlandAPI::createFunctionHook(PHANDLE, drawAddr, (void*)&hkDraw);
    g_inputHook = HyprlandAPI::createFunctionHook(PHANDLE, inputAddr, (void*)&hkInput);
    if (!g_drawHook || !g_inputHook || !g_drawHook->hook() || !g_inputHook->hook())
        fail("failed to hook groupbar");

    // the sidebar's extra row (its windows reserve the terminal's strip above their tabs)
    void* posAddr = findMember("getPositioningInfo", "CHyprGroupBarDecoration::getPositioningInfo");
    if (posAddr) {
        g_posHook = HyprlandAPI::createFunctionHook(PHANDLE, posAddr, (void*)&hkPositioning);
        if (g_posHook)
            g_posHook->hook();
    }

    void* dragEndAddr = findMember("dragEnd", "CDragStateController::dragEnd");
    if (dragEndAddr) {
        g_dragEndHook = HyprlandAPI::createFunctionHook(PHANDLE, dragEndAddr, (void*)&hkDragEnd);
        if (g_dragEndHook)
            g_dragEndHook->hook();
    }

    HyprlandAPI::addLuaFunction(PHANDLE, "hyprtabs", "open_in", ::luaOpenIn);

    static auto P  = Event::bus()->m_events.config.reloaded.listen([] {
        g_texCache.clear();
        ensureAllGroupedLater();
    });
    static auto P6 = Event::bus()->m_events.input.mouse.move.listen([](Vector2D, Event::SCallbackInfo&) {
        const Vector2D C = g_pInputManager->getMouseCoordsInternal();
        for (const auto& wref : g_barOwners) {
            const auto W = wref.lock();
            if (!W)
                continue;
            const auto DECO = W->presentation().decoration(DECORATION_GROUPBAR);
            if (!DECO)
                continue;
            auto* const GB  = sc<CHyprGroupBarDecoration*>(DECO.get());
            const auto  BOX = GB->assignedBoxGlobal().expand(2);
            if (BOX.containsPoint(C) || BOX.containsPoint(g_lastCursor))
                GB->damageEntire();
        }
        g_lastCursor = C;
        tabDragMove(C);
        updateDrag(C);
        handleMouseMove();
    });
    static auto P7 = Event::bus()->m_events.input.mouse.button.listen([](IPointer::SButtonEvent e, Event::SCallbackInfo& info) {
        if (e.state == WL_POINTER_BUTTON_STATE_RELEASED)
            g_tabPress.armed = false;
        handleMouseButton(e, info);
    });
    static auto P8 = Event::bus()->m_events.render.stage.listen([](const Event::SRenderStageEvent& ev) { handleRender(ev); });
    static auto P2 = Event::bus()->m_events.window.open.listen([](PHLWINDOW w) { onWindowOpen(w); });
    static auto P3 = Event::bus()->m_events.window.moveToWorkspace.listen([](PHLWINDOW, PHLWORKSPACE) { ensureAllGroupedLater(); });
    static auto P4 = Event::bus()->m_events.window.floating.listen([](PHLWINDOW) { ensureAllGroupedLater(); });
    static auto P5 = Event::bus()->m_events.window.active.listen([](PHLWINDOW, Desktop::eFocusReason) { ensureAllGroupedLater(); });

    HyprlandAPI::reloadConfig();

    return {"hyprtabs", "Chrome-style trapezoid tabs for groups", "Vessel", "0.1"};
}

APICALL EXPORT void PLUGIN_EXIT() {
    g_texCache.clear();

    // Hyprland 0.57 crashes on shutdown when windows are grouped: CCompositor::cleanup() clears the
    // workspaces before the windows, and a window's group teardown then re-assigns the group to a
    // workspace that no longer exists (CWindowGroupTarget::onUpdateSpace). Plugins are unloaded
    // before that, so dissolve every group here while workspaces still exist.
    if (g_pCompositor && g_pCompositor->m_isShuttingDown) {
        g_shuttingDown = true;
        std::vector<SP<Desktop::View::CGroup>> groups;
        for (const auto& g : Desktop::View::groups())
            if (const auto G = g.lock())
                groups.push_back(G);
        for (const auto& G : groups)
            G->destroy();
    }
}
