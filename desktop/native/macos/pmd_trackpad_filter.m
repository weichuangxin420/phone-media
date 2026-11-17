/* 本进程、指定投屏窗口内的滚轮过滤。没有全局监听、事件注入或辅助功能权限。 */
#import <AppKit/AppKit.h>
#include <node_api.h>
#include <math.h>
#include <string.h>
#include "pmd_trackpad_policy.h"

static id monitor;
static __weak NSView *targetView;
static NSRect pictureBounds;
static uint64_t physicalEvents, momentumDropped, endedEvents;

static void stop_filter(void) {
    if (monitor) [NSEvent removeMonitor:monitor];
    monitor = nil;
    targetView = nil;
}

static void cleanup(void *unused) { stop_filter(); }

static napi_value start(napi_env env, napi_callback_info info) {
    napi_value args[5], result;
    size_t argc = 5, length = 0;
    void *bytes = NULL;
    bool isBuffer = false;
    double values[4];
    napi_get_cb_info(env, info, &argc, args, NULL, NULL);
    if (argc != 5 || ![NSThread isMainThread]
        || napi_is_buffer(env, args[0], &isBuffer) != napi_ok || !isBuffer
        || napi_get_buffer_info(env, args[0], &bytes, &length) != napi_ok || length != sizeof(void *)) {
        napi_throw_error(env, NULL, "Invalid trackpad window handle");
        return NULL;
    }
    for (int i = 0; i < 4; i++) {
        if (napi_get_value_double(env, args[i + 1], &values[i]) != napi_ok
            || !isfinite(values[i]) || values[i] < 0 || values[i] > 20000
            || (i >= 2 && values[i] == 0)) {
            napi_throw_error(env, NULL, "Invalid trackpad picture bounds");
            return NULL;
        }
    }
    void *address = NULL;
    memcpy(&address, bytes, sizeof(address));
    NSView *view = (__bridge NSView *)address;
    if (!view || !view.window) {
        napi_throw_error(env, NULL, "Trackpad window is closed");
        return NULL;
    }
    targetView = view;
    pictureBounds = NSMakeRect(values[0], values[1], values[2], values[3]);
    if (!monitor) {
        physicalEvents = momentumDropped = endedEvents = 0;
        monitor = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskScrollWheel handler:^NSEvent *(NSEvent *event) {
            NSView *current = targetView;
            if (!current || event.window != current.window) return event;
            NSPoint point = [current convertPoint:event.locationInWindow fromView:nil];
            // Chromium client rect 使用左上角原点；原生 NSView 可能不 flipped。
            if (!current.isFlipped) point.y = NSHeight(current.bounds) - point.y;
            bool inside = NSPointInRect(point, pictureBounds);
            bool modified = (event.modifierFlags & (NSEventModifierFlagControl | NSEventModifierFlagCommand)) != 0;
            if (pmd_drop_trackpad_momentum(true, true, inside, modified, event.momentumPhase)) {
                momentumDropped++;
                return nil;
            }
            if (inside && !modified) {
                physicalEvents++;
                if (event.phase & (NSEventPhaseEnded | NSEventPhaseCancelled)) endedEvents++;
            }
            return event;
        }];
        if (!monitor) {
            stop_filter();
            napi_throw_error(env, NULL, "Trackpad local monitor unavailable");
            return NULL;
        }
    }
    napi_get_undefined(env, &result);
    return result;
}

static napi_value stop(napi_env env, napi_callback_info info) {
    stop_filter();
    napi_value result;
    napi_get_undefined(env, &result);
    return result;
}

static void field(napi_env env, napi_value object, const char *name, uint64_t count) {
    napi_value value;
    napi_create_double(env, (double)count, &value);
    napi_set_named_property(env, object, name, value);
}

static napi_value stats(napi_env env, napi_callback_info info) {
    napi_value result;
    napi_create_object(env, &result);
    field(env, result, "physicalEvents", physicalEvents);
    field(env, result, "momentumDropped", momentumDropped);
    field(env, result, "endedEvents", endedEvents);
    return result;
}

NAPI_MODULE_INIT() {
    napi_property_descriptor methods[] = {
        {"start", NULL, start, NULL, NULL, NULL, napi_default, NULL},
        {"stop", NULL, stop, NULL, NULL, NULL, napi_default, NULL},
        {"stats", NULL, stats, NULL, NULL, NULL, napi_default, NULL},
    };
    napi_define_properties(env, exports, 3, methods);
    napi_add_env_cleanup_hook(env, cleanup, NULL);
    return exports;
}
