/* Read the current atomic KMS state of the controller-selected GB10. */
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

static bool property(int fd, uint32_t id, uint32_t type, const char *name, uint64_t *value) {
    drmModeObjectPropertiesPtr props = drmModeObjectGetProperties(fd, id, type);
    if (!props)
        return false;
    bool found = false;
    for (uint32_t i = 0; i < props->count_props && !found; i++) {
        drmModePropertyPtr prop = drmModeGetProperty(fd, props->props[i]);
        if (prop) {
            if (strcmp(prop->name, name) == 0) {
                *value = props->prop_values[i];
                found = true;
            }
            drmModeFreeProperty(prop);
        }
    }
    drmModeFreeObjectProperties(props);
    return found;
}

/* 0 = active scanout, 2 = no active noncursor framebuffer, 1 = observation failed. */
int main(int argc, char **argv) {
    if (argc != 2)
        return 1;
    int fd = open(argv[1], O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        return 1;
    int result = 1;
    if (drmSetClientCap(fd, DRM_CLIENT_CAP_ATOMIC, 1) == 0) {
        drmModePlaneResPtr planes = drmModeGetPlaneResources(fd);
        if (planes) {
            result = 2;
            for (uint32_t i = 0; i < planes->count_planes; i++) {
                drmModePlanePtr plane = drmModeGetPlane(fd, planes->planes[i]);
                if (!plane) {
                    result = 1;
                    continue;
                }
                if (plane->crtc_id && plane->fb_id) {
                    uint64_t type, active;
                    if (!property(fd, plane->plane_id, DRM_MODE_OBJECT_PLANE, "type", &type)
                        || !property(fd, plane->crtc_id, DRM_MODE_OBJECT_CRTC, "ACTIVE", &active))
                        result = 1;
                    else if ((type == DRM_PLANE_TYPE_PRIMARY || type == DRM_PLANE_TYPE_OVERLAY) && active == 1)
                        result = 0;
                }
                drmModeFreePlane(plane);
                if (result == 0)
                    break;
            }
            drmModeFreePlaneResources(planes);
        }
    }
    close(fd);
    return result;
}
