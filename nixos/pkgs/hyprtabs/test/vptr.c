// press-and-drag through wlr-virtual-pointer, for testing in a nested compositor only (its WAYLAND_DISPLAY).
// usage: vptr W H x0 y0 x1 y1 steps   (absolute coords in a WxH output)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include <wayland-client.h>
#include "virtual-pointer.h"
static struct zwlr_virtual_pointer_manager_v1 *mgr; static struct wl_seat *seat;
static void reg(void *d, struct wl_registry *r, uint32_t n, const char *i, uint32_t v) {
  if (!strcmp(i, zwlr_virtual_pointer_manager_v1_interface.name)) mgr = wl_registry_bind(r, n, &zwlr_virtual_pointer_manager_v1_interface, 1);
  else if (!strcmp(i, wl_seat_interface.name)) seat = wl_registry_bind(r, n, &wl_seat_interface, 1);
}
static void unreg(void *d, struct wl_registry *r, uint32_t n) {}
static const struct wl_registry_listener rl = {reg, unreg};
static uint32_t ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000 + t.tv_nsec / 1000000; }
int main(int c, char **v) {
  if (c < 8) return 2;
  int W = atoi(v[1]), H = atoi(v[2]); double x0 = atof(v[3]), y0 = atof(v[4]), x1 = atof(v[5]), y1 = atof(v[6]); int n = atoi(v[7]);
  struct wl_display *d = wl_display_connect(NULL); if (!d) return 1;
  struct wl_registry *r = wl_display_get_registry(d); wl_registry_add_listener(r, &rl, NULL); wl_display_roundtrip(d);
  if (!mgr) { fprintf(stderr, "no virtual pointer\n"); return 1; }
  struct zwlr_virtual_pointer_v1 *p = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(mgr, seat);
#define MOVE(x, y) do { zwlr_virtual_pointer_v1_motion_absolute(p, ms(), (uint32_t)(x), (uint32_t)(y), W, H); zwlr_virtual_pointer_v1_frame(p); wl_display_roundtrip(d); usleep(20000); } while (0)
  MOVE(x0, y0); usleep(200000);
  zwlr_virtual_pointer_v1_button(p, ms(), 272, 1); zwlr_virtual_pointer_v1_frame(p); wl_display_roundtrip(d); usleep(100000);
  for (int i = 1; i <= n; i++) MOVE(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n);
  usleep(200000);
  zwlr_virtual_pointer_v1_button(p, ms(), 272, 0); zwlr_virtual_pointer_v1_frame(p); wl_display_roundtrip(d);
  usleep(200000); wl_display_disconnect(d); return 0;
}
