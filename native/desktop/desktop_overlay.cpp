// SPDX-License-Identifier: AGPL-3.0-or-later
// SteamVR dashboard viewer. The only image source is a framed byte stream on stdin.
// Only the active dashboard tab reports pointer events to the permission broker. No
// application manifest, settings writes or VR server management.
#include <openvr.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GL/glx.h>
#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <fcntl.h>
#include <poll.h>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <unistd.h>
#include <vector>

namespace {
using namespace std::chrono_literals;
constexpr char key[] = "org.pico-business-linux.cachyos.desktop";
volatile std::sig_atomic_t stop = 0, request_show = 0, approved = 0;
void on_signal(int sig) {
    if (sig == SIGUSR1) request_show = 1;
    else if (sig == SIGUSR2) approved = 1;
    else stop = 1;
}

struct Options {
    std::string runtime;
    int width = 0, height = 0;
    bool show = false, flip = false, check = false, standby = false;
};

Options parse(int argc, char **argv) {
    Options opts;
    auto dimension = [](std::string_view s) {
        int value{};
        auto end = s.data() + s.size();
        auto result = std::from_chars(s.data(), end, value);
        if (result.ec != std::errc{} || result.ptr != end || value <= 0 || value > 8192)
            throw std::runtime_error("Bilddimension muss zwischen 1 und 8192 liegen.");
        return value;
    };
    for (int i = 1; i < argc; ++i) {
        std::string_view arg(argv[i]);
        if (arg == "--show") opts.show = true;
        else if (arg == "--standby") opts.standby = true;
        else if (arg == "--flip-y") opts.flip = true;
        else if (arg == "--check-stream") opts.check = true;
        else if (arg == "--width" && i + 1 < argc) opts.width = dimension(argv[++i]);
        else if (arg == "--height" && i + 1 < argc) opts.height = dimension(argv[++i]);
        else if (arg == "--runtime" && i + 1 < argc) opts.runtime = argv[++i];
        else if (arg == "--help") {
            std::puts("pbs-desktop-overlay --width W --height H (--runtime /.../SteamVR [--show | --standby] [--flip-y] | --check-stream)\n"
                      "--standby: erstes Bild als Startseite, aktiver Tab meldet VISIBLE 1, Mausereignisse nur im aktiven Reiter.\n"
                      "stdin: RGBA/RGBX, 4*W*H Bytes je Bild, oben links beginnend. SIGUSR1 zeigt den Tab.");
            std::exit(0);
        } else throw std::runtime_error("Ungültige oder unvollständige Option " + std::string(arg));
    }
    if (!opts.width || !opts.height || opts.width * opts.height > 16 * 1024 * 1024)
        throw std::runtime_error("--width und --height angeben, maximal 16 MiPixel.");
    if (opts.standby && opts.show)
        throw std::runtime_error("--standby und --show schließen einander aus.");
    if (opts.check && (!opts.runtime.empty() || opts.show || opts.flip || opts.standby))
        throw std::runtime_error("--check-stream nur zusammen mit Breite und Höhe verwenden.");
    if (!opts.check && (opts.runtime.empty() || opts.runtime[0] != '/'))
        throw std::runtime_error("--runtime muss das absolute SteamVR-Verzeichnis sein.");
    return opts;
}

// Keep the line protocol separate from any loader/runtime output to stdout.
int status_fd = STDOUT_FILENO;
void status(std::string_view line) {
    ssize_t n;
    do n = write(status_fd, line.data(), line.size()); while (n < 0 && errno == EINTR);
    if (n != ssize_t(line.size())) stop = 1;
}

struct Graphics {
    Display *display{};
    GLXPbuffer pbuffer{};
    GLXContext glx{};
    EGLDisplay egl = EGL_NO_DISPLAY;
    EGLSurface surface = EGL_NO_SURFACE;
    EGLContext context = EGL_NO_CONTEXT;
    GLuint texture{};

    // Xwayland, if available, is used exclusively to obtain an off-screen GL context.
    bool try_glx() {
        display = XOpenDisplay(nullptr);
        int error_base{}, event_base{};
        if (!display || !glXQueryExtension(display, &error_base, &event_base)) return false;
        int n{};
        int attrs[] = {GLX_DRAWABLE_TYPE, GLX_PBUFFER_BIT, GLX_RENDER_TYPE, GLX_RGBA_BIT,
                       GLX_RED_SIZE, 8, GLX_GREEN_SIZE, 8, GLX_BLUE_SIZE, 8, None};
        auto list = glXChooseFBConfig(display, DefaultScreen(display), attrs, &n);
        if (!list || !n) {
            if (list) XFree(list);
            return false;
        }
        int p[] = {GLX_PBUFFER_WIDTH, 1, GLX_PBUFFER_HEIGHT, 1, None};
        pbuffer = glXCreatePbuffer(display, list[0], p);
        if (pbuffer) glx = glXCreateNewContext(display, list[0], GLX_RGBA_TYPE, nullptr, True);
        XFree(list);
        return glx && glXMakeContextCurrent(display, pbuffer, pbuffer, glx);
    }

    bool try_egl() {
        egl = eglGetPlatformDisplay(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, nullptr);
        if (egl == EGL_NO_DISPLAY || !eglInitialize(egl, nullptr, nullptr)) {
            egl = eglGetDisplay(EGL_DEFAULT_DISPLAY);
            if (egl == EGL_NO_DISPLAY || !eglInitialize(egl, nullptr, nullptr)) return false;
        }
        if (!eglBindAPI(EGL_OPENGL_API)) return false;
        EGLConfig config{};
        EGLint count{};
        EGLint attrs[] = {EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_BIT,
                          EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE};
        if (!eglChooseConfig(egl, attrs, &config, 1, &count) || !count) return false;
        EGLint geom[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
        surface = eglCreatePbufferSurface(egl, config, geom);
        context = eglCreateContext(egl, config, EGL_NO_CONTEXT, nullptr);
        return surface != EGL_NO_SURFACE && context != EGL_NO_CONTEXT &&
               eglMakeCurrent(egl, surface, surface, context);
    }

    void open(const Options &o) {
        XInitThreads();
        bool use_glx = try_glx();
        if (!use_glx && !try_egl())
            throw std::runtime_error("Kein OpenGL-Kontext über Xwayland/GLX oder EGL möglich.");
        auto renderer = reinterpret_cast<const char *>(glGetString(GL_RENDERER));
        if (!renderer) throw std::runtime_error("OpenGL-Kontext nicht aktiv.");
        std::fprintf(stderr, "OpenGL %s: %s\n", use_glx ? "GLX" : "EGL", renderer);
        glGenTextures(1, &texture);
        glBindTexture(GL_TEXTURE_2D, texture);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, o.width, o.height, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
        if (!texture || glGetError() != GL_NO_ERROR)
            throw std::runtime_error("OpenGL-Textur konnte nicht angelegt werden.");
    }

    ~Graphics() {
        if (texture) glDeleteTextures(1, &texture);
        if (egl != EGL_NO_DISPLAY) {
            eglMakeCurrent(egl, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
            if (context != EGL_NO_CONTEXT) eglDestroyContext(egl, context);
            if (surface != EGL_NO_SURFACE) eglDestroySurface(egl, surface);
            eglTerminate(egl);
        }
        if (display) {
            if (glx) {
                glXMakeContextCurrent(display, None, None, nullptr);
                glXDestroyContext(display, glx);
            }
            if (pbuffer) glXDestroyPbuffer(display, pbuffer);
            XCloseDisplay(display);
        }
    }
};

// The dashboard thumbnail is generated in memory. Never show a desktop preview in it.
constexpr int icon_size = 96;
auto icon() {
    std::array<unsigned char, icon_size * icon_size * 4> pixels{};
    for (int y = 0; y < icon_size; ++y) {
        for (int x = 0; x < icon_size; ++x) {
            auto rect = [=](int l, int t, int r, int b) {
                return x >= l && x < r && y >= t && y < b;
            };
            auto *p = pixels.data() + (y * icon_size + x) * 4;
            if (rect(8, 15, 88, 69) || rect(44, 68, 52, 77) || rect(29, 76, 67, 82)) {
                p[0] = 229; p[1] = 255; p[2] = 250; p[3] = 255;
            }
            if (rect(14, 21, 82, 61)) {
                bool slash = x + y / 2 >= 62 && x + y / 2 <= 72 && y > 27 && y < 55;
                p[0] = slash ? 137 : 7; p[1] = slash ? 255 : 46; p[2] = slash ? 198 : 66;
            }
        }
    }
    return pixels;
}

// No cropped or mirrored texture bounds. OpenVR reports GL coordinates with
// the origin at bottom left. All further processing is top-down, per monitor.
std::string pointer_line(const vr::VREvent_t &event, int width, int height) {
    auto kind = event.eventType;
    if (kind == vr::VREvent_FocusLeave) return "R\n";
    if ((kind == vr::VREvent_ScrollDiscrete || kind == vr::VREvent_MouseMove ||
         kind == vr::VREvent_MouseButtonDown || kind == vr::VREvent_MouseButtonUp) &&
        (!std::isfinite(event.eventAgeSeconds) || event.eventAgeSeconds > .25f))
        return "R\n";
    if (kind == vr::VREvent_ScrollDiscrete) {
        const float delta = event.data.scroll.ydelta;
        if (!std::isfinite(delta) || delta == 0) return {};
        int steps = std::clamp(int(std::round(std::min(std::abs(delta), 8.f))), 1, 8);
        return "S " + std::to_string(delta < 0 ? steps : -steps) + "\n";
    }
    const bool move = kind == vr::VREvent_MouseMove;
    const bool down = kind == vr::VREvent_MouseButtonDown;
    const bool up = kind == vr::VREvent_MouseButtonUp;
    if (!move && !down && !up) return {};
    const auto &m = event.data.mouse;
    if (!std::isfinite(m.x) || !std::isfinite(m.y) ||
        m.x < 0 || m.x > width || m.y < 0 || m.y > height)
        return "R\n";
    if (!move && m.button != vr::VRMouseButton_Left && m.button != vr::VRMouseButton_Right &&
        m.button != vr::VRMouseButton_Middle) return {};
    std::string start = move ? "M " : std::string(down ? "D " : "U ") + std::to_string(m.button) + " ";
    return start + std::to_string(std::lround(1000000. * m.x / width)) + " " +
           std::to_string(std::lround(1000000. * (1. - double(m.y) / height))) + "\n";
}

struct Dashboard {
    void *lib{};
    decltype(&vr::VR_ShutdownInternal) shutdown{};
    vr::IVRSystem *system{};
    vr::IVROverlay *api{};
    vr::VROverlayHandle_t main_handle{}, thumb{};
    bool initialized{}, first = true, standby{}, mouse{}, live_image{};
    int visible = -1, width{}, height{};
    GLuint texture{};
    std::chrono::steady_clock::time_point next_live{};
    std::vector<unsigned char> start_page, gl_rows;
    bool invert_rows = true;
    std::array<unsigned char, icon_size * icon_size * 4> image = icon();

    template<class T> T symbol(const char *name) {
        auto ptr = dlsym(lib, name);
        if (!ptr) throw std::runtime_error("Fehlendes OpenVR-Symbol " + std::string(name));
        return reinterpret_cast<T>(ptr);
    }

    void check(vr::EVROverlayError err, const char *where) const {
        if (err == vr::VROverlayError_None) return;
        auto name = api->GetOverlayErrorNameFromEnum(err);
        throw std::runtime_error(std::string(where) + ": " + (name ? name : "OpenVR-Fehler"));
    }

    void connect(const Options &o, GLuint gl_texture) {
        width = o.width;
        height = o.height;
        texture = gl_texture;
        standby = o.standby;
        lib = dlopen((o.runtime + "/bin/linux64/libopenvr_api.so").c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!lib) throw std::runtime_error(dlerror());
        auto init = symbol<decltype(&vr::VR_InitInternal2)>("VR_InitInternal2");
        shutdown = symbol<decltype(shutdown)>("VR_ShutdownInternal");
        auto get = symbol<decltype(&vr::VR_GetGenericInterface)>("VR_GetGenericInterface");
        auto describe = symbol<decltype(&vr::VR_GetVRInitErrorAsEnglishDescription)>("VR_GetVRInitErrorAsEnglishDescription");
        vr::EVRInitError err{};
        // Only Background guarantees that an absent SteamVR server will not be started.
        init(&err, vr::VRApplication_Background, nullptr);
        if (err != vr::VRInitError_None) {
            auto reason = describe(err);
            throw std::runtime_error(std::string("SteamVR-Verbindung fehlgeschlagen: ") + (reason ? reason : "OpenVR"));
        }
        initialized = true;
        system = static_cast<vr::IVRSystem *>(get(vr::IVRSystem_Version, &err));
        if (!system || err != vr::VRInitError_None ||
            system->SetSDKVersion(vr::k_nSteamVRVersionMajor, vr::k_nSteamVRVersionMinor,
                                  vr::k_nSteamVRVersionBuild) != vr::VRInitError_None)
            throw std::runtime_error("Inkompatible SteamVR-Version.");
        api = static_cast<vr::IVROverlay *>(get(vr::IVROverlay_Version, &err));
        if (!api || err != vr::VRInitError_None)
            throw std::runtime_error("SteamVR stellt IVROverlay nicht bereit.");
        vr::VROverlayHandle_t main_id{}, thumb_id{};
        check(api->CreateDashboardOverlay(key, "Linux VR", &main_id, &thumb_id), "CreateDashboardOverlay");
        main_handle = main_id;
        thumb = thumb_id;
        {
            const vr::HmdVector2_t scale{{static_cast<float>(width), static_cast<float>(height)}};
            mouse = api->SetOverlayInputMethod(main_handle, vr::VROverlayInputMethod_Mouse) == vr::VROverlayError_None &&
                    api->SetOverlayMouseScale(main_handle, &scale) == vr::VROverlayError_None;
            if (mouse) {
                api->SetOverlayFlag(main_handle, vr::VROverlayFlags_SendVRDiscreteScrollEvents, true);
                api->SetOverlayFlag(main_handle, vr::VROverlayFlags_EnableClickStabilization, true);
            } else status("NO_MOUSE\n");
        }
        if (!mouse)
            check(api->SetOverlayInputMethod(main_handle, vr::VROverlayInputMethod_None), "SetOverlayInputMethod");
        check(api->SetOverlayWidthInMeters(main_handle, 2.55f), "SetOverlayWidthInMeters");
        check(api->SetOverlayFlag(main_handle, vr::VROverlayFlags_IgnoreTextureAlpha, true), "IgnoreTextureAlpha");
        // Top-down pipe data starts at GL row zero, the bottom of the GL texture.
        invert_rows = !o.flip;
        if (invert_rows) gl_rows.resize(size_t(width) * height * 4);
        vr::VRTextureBounds_t bounds{0.f, 0.f, 1.f, 1.f};
        check(api->SetOverlayTextureBounds(main_handle, &bounds), "SetOverlayTextureBounds");
        check(api->SetOverlayRaw(thumb, image.data(), icon_size, icon_size, 4), "SetOverlayRaw (Icon)");
        if (o.show) request_show = 1;
    }

    void pump() {
        vr::VREvent_t event{};
        auto consume = [&] {
            if (event.eventType == vr::VREvent_Quit) {
                system->AcknowledgeQuit_Exiting();
                stop = 1;
            } else if (event.eventType == vr::VREvent_DriverRequestedQuit) {
                stop = 1;
            }
        };
        std::string events, last_move;
        bool hidden = false, release = false;
        while (!stop && system->PollNextEvent(&event, sizeof(event))) {
            consume();
            if (event.eventType == vr::VREvent_DashboardDeactivated) hidden = true;
            if (event.eventType == vr::VREvent_TrackedDeviceDeactivated) release = true;
        }
        for (auto handle : {main_handle, thumb}) {
            while (!stop && api->PollNextOverlayEvent(handle, &event, sizeof(event))) {
                consume();
                if (handle == main_handle && event.eventType == vr::VREvent_OverlayHidden)
                    hidden = true;
                if (mouse && handle == main_handle && visible == 1) {
                    auto line = pointer_line(event, width, height);
                    if (line.empty()) continue;
                    if (line[0] == 'M') {
                        last_move = line;
                    } else {
                        events += last_move;
                        last_move.clear();
                        events += line;
                    }
                    if (events.size() > 3500) { events = "R\n"; break; }
                }
            }
        }
        if (stop || first) return;
        if (request_show) {
            request_show = 0;
            api->ShowDashboard(key);
        }
        // Observe even a quick hide/show that finished between two polls.
        bool now = !hidden && api->IsOverlayVisible(main_handle) && api->IsActiveDashboardOverlay(main_handle);
        if (now != visible) {
            visible = now;
            next_live = {};
            if (standby) approved = 0;
            status(now ? "VISIBLE 1\n" : "VISIBLE 0\n");
            if (!now && live_image) {
                if (standby) upload(start_page.data());
                live_image = false;
            }
        }
        if (now && release) status("R\n");
        else if (now && (!events.empty() || !last_move.empty())) status(events + last_move);
    }

    void upload(const unsigned char *data) {
        // SetOverlayTexture may change the bound texture. Rebind the same allocation each frame.
        glBindTexture(GL_TEXTURE_2D, texture);
        if (invert_rows) {
            const size_t row = size_t(width) * 4;
            for (int y = 0; y < height; y++)
                std::memcpy(gl_rows.data() + row * (height-1-y), data + row * y, row);
            data = gl_rows.data();
        }
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, data);
        if (glGetError() != GL_NO_ERROR)
            throw std::runtime_error("OpenGL-Upload des Desktopbilds fehlgeschlagen.");
        vr::Texture_t frame{reinterpret_cast<void *>(uintptr_t(texture)), vr::TextureType_OpenGL, vr::ColorSpace_Gamma};
        check(api->SetOverlayTexture(main_handle, &frame), "SetOverlayTexture");
        glFlush();
    }

    void submit(const std::vector<unsigned char> &data) {
        if (!first && (visible == 0 || (standby && !approved))) return;
        if (standby && first) start_page = data;
        live_image = !first || !standby;
        upload(data.data());
        // Require a fresh image after each resume. Keep reporting successful
        // uploads so that the broker can revoke input if the image freezes.
        auto now = std::chrono::steady_clock::now();
        if (visible == 1 && live_image && now >= next_live) {
            status("LIVE\n");
            next_live = now + 250ms;
        }
        if (first) {
            first = false;
            status("FRAME\n");
            pump();
        }
    }

    ~Dashboard() {
        if (main_handle) {
            api->ClearOverlayTexture(main_handle);
            // SteamVR manages the thumbnail as a child. It cannot be destroyed separately.
            api->DestroyOverlay(main_handle);
        }
        if (initialized) shutdown();
        if (lib) dlclose(lib);
    }
};

// A paused writer may leave the pipe open indefinitely, even in the middle of a
// frame. Keep polling SteamVR while waiting so the producer can resume on VISIBLE 1.
void run(const Options &o, Dashboard &dashboard) {
    using Clock = std::chrono::steady_clock;
    auto due = Clock::now();
    std::vector<unsigned char> data(size_t(o.width) * o.height * 4);
    size_t used = 0, frames = 0;
    status("READY\n");
    while (!stop) {
        auto now = Clock::now();
        if (now >= due || (request_show && !dashboard.first)) {
            if (!o.check) dashboard.pump();
            due = now + (dashboard.visible == 1 ? 8ms : 50ms);
            if (stop) break;
        }
        // The launcher owns the status pipe. If its read end disappears while
        // capture is paused, release the dashboard even though stdin stays open.
        pollfd fds[] = {{STDIN_FILENO, POLLIN, 0}, {status_fd, 0, 0}};
        auto wait = std::chrono::ceil<std::chrono::milliseconds>(due - Clock::now());
        int ready = poll(fds, 2, std::clamp<int>(wait.count(), 0, 50));
        if (ready < 0) {
            if (errno == EINTR) continue;
            throw std::runtime_error(strerror(errno));
        }
        if (fds[1].revents & (POLLERR | POLLHUP | POLLNVAL)) return;
        if (!ready || stop) continue;
        auto n = read(STDIN_FILENO, data.data() + used, data.size() - used);
        if (n == 0) break;
        if (n < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
            throw std::runtime_error(strerror(errno));
        }
        used += size_t(n);
        if (used < data.size()) continue;
        if (o.check) {
            if (!frames) status("FRAME\n");
        } else {
            dashboard.submit(data);
        }
        ++frames;
        used = 0;
    }
    if (!stop && (used || !frames))
        throw std::runtime_error(used ? "Unvollständiges Bild am Ende des Datenstroms." : "Kein Desktopbild empfangen.");
    if (o.check) status("FRAMES " + std::to_string(frames) + "\n");
}
} // namespace

int main(int argc, char **argv) {
    try {
        auto opts = parse(argc, argv);
        const rlimit no_core{0, 0};
        if (setrlimit(RLIMIT_CORE, &no_core) != 0)
            throw std::runtime_error("Core-Dumps konnten nicht deaktiviert werden.");
        if (fcntl(STDIN_FILENO, F_GETFL) < 0 || isatty(STDIN_FILENO))
            throw std::runtime_error("Eine Eingabepipe mit Desktopbildern ist erforderlich.");
        struct sigaction action{};
        action.sa_handler = on_signal;
        sigemptyset(&action.sa_mask);
        for (auto sig : {SIGINT, SIGTERM, SIGHUP, SIGUSR1, SIGUSR2})
            if (sigaction(sig, &action, nullptr)) throw std::runtime_error(strerror(errno));
        std::signal(SIGPIPE, SIG_IGN);
        status_fd = fcntl(STDOUT_FILENO, F_DUPFD_CLOEXEC, 3);
        if (status_fd == -1 || dup2(STDERR_FILENO, STDOUT_FILENO) == -1)
            throw std::runtime_error("Statusausgabe nicht verfügbar.");
        Graphics graphics;
        Dashboard dashboard;
        if (!opts.check) {
            graphics.open(opts);
            dashboard.connect(opts, graphics.texture);
        }
        // A pipe-based kernel core_pattern can ignore RLIMIT_CORE. Disable
        // dumpability as well, before accepting any desktop pixels.
        if (prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0)
            throw std::runtime_error("Prozessabbilder konnten nicht deaktiviert werden.");
        run(opts, dashboard);
        return 0;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "Linux VR-Overlay: %s\n", error.what());
        return 1;
    }
}
