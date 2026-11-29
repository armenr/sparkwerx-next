/* Exercise the selected Wayland display and its vendor GLES context as the login user. */
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <wayland-client.h>

int main(void) {
    struct wl_display *wayland = wl_display_connect(NULL);
    if (!wayland) return 1;
    EGLDisplay display = eglGetPlatformDisplay(EGL_PLATFORM_WAYLAND_KHR, wayland, NULL);
    EGLConfig config;
    EGLint count = 0;
    const EGLint attributes[] = { EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_SURFACE_TYPE,
                                  EGL_WINDOW_BIT, EGL_NONE };
    const EGLint context_attributes[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    int status = 1;
    if (display != EGL_NO_DISPLAY && eglInitialize(display, NULL, NULL) &&
        eglBindAPI(EGL_OPENGL_ES_API) && eglChooseConfig(display, attributes, &config, 1, &count) && count == 1) {
        EGLContext context = eglCreateContext(display, config, EGL_NO_CONTEXT, context_attributes);
        if (context != EGL_NO_CONTEXT) {
            if (eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, context)) {
                const char *vendor = (const char *) glGetString(GL_VENDOR);
                const char *renderer = (const char *) glGetString(GL_RENDERER);
                if (vendor && renderer) {
                    printf("%s\n%s\n", vendor, renderer);
                    status = 0;
                }
                eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
            }
            eglDestroyContext(display, context);
        }
        eglTerminate(display);
    }
    wl_display_disconnect(wayland);
    return status;
}
