/* 仅拦截本应用投屏画面内的精确滚动，没有全局监听、事件注入或辅助功能权限。 */
#import <AppKit/AppKit.h>
#include <dispatch/dispatch.h>
#include <node_api.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include "pmd_trackpad_policy.h"

static id monitor;
static __weak NSView *targetView;
static NSRect pictureBounds;
static napi_threadsafe_function wheelCallback;
static bool preciseGesture;
static double gestureX, gestureY;
static uint64_t generation, gestureToken, physicalEvents, momentumForwarded, endedEvents, inputDropped;
static unsigned int queuedUpdates;
enum { WHEEL_QUEUE_LIMIT = 8, WHEEL_UPDATE_LIMIT = 6, WHEEL_MAX_AGE_MS = 32 };

enum { WHEEL_UPDATE, WHEEL_END, WHEEL_CANCEL };
typedef struct {
    uint64_t generation;
    int phase;
    bool momentum;
    double deltaX, deltaY, timestamp, x, y;
} PreciseWheel;

static void stop_filter(void) {
    if (monitor) [NSEvent removeMonitor:monitor];
    monitor = nil;
    targetView = nil;
    preciseGesture = false;
    generation++;
    gestureToken++;
    queuedUpdates = 0;
    if (wheelCallback) napi_release_threadsafe_function(wheelCallback, napi_tsfn_abort);
    wheelCallback = NULL;
}

static void cleanup(void *unused) { stop_filter(); }

static void dispatch_wheel(napi_env env, napi_value callback, void *unused, void *data) {
    PreciseWheel *wheel = data;
    if (env && callback && wheel->generation == generation) {
        if (wheel->phase == WHEEL_UPDATE) queuedUpdates--;
        double age = ([NSProcessInfo processInfo].systemUptime - wheel->timestamp) * 1000;
        // 结束信号即使延迟也得送出去；过期位移不能补播。
        if (wheel->phase != WHEEL_UPDATE || age < WHEEL_MAX_AGE_MS) {
            napi_value receiver, args[8];
            napi_get_undefined(env, &receiver);
            napi_create_int32(env, wheel->phase, &args[0]);
            napi_create_double(env, wheel->deltaX, &args[1]);
            napi_create_double(env, wheel->deltaY, &args[2]);
            napi_create_double(env, wheel->timestamp * 1000, &args[3]);
            napi_create_double(env, fmax(0, age), &args[4]);
            napi_create_double(env, wheel->x, &args[5]);
            napi_create_double(env, wheel->y, &args[6]);
            napi_get_boolean(env, wheel->momentum, &args[7]);
            napi_call_function(env, receiver, callback, 8, args, NULL);
        } else {
            inputDropped++;
        }
    }
    free(wheel);
}

static void submit_wheel(NSEvent *event, int phase, bool momentum) {
    // 只限制位移的名额，给松手/取消留空间；主进程忙时不会堵住 AppKit。
    if (phase == WHEEL_UPDATE && queuedUpdates >= WHEEL_UPDATE_LIMIT) {
        inputDropped++;
        return;
    }
    PreciseWheel *wheel = malloc(sizeof(*wheel));
    if (wheel) {
        *wheel = (PreciseWheel){
            .generation = generation,
            .phase = phase,
            .momentum = momentum,
            // AppKit 的符号与 DOM WheelEvent 相反，沿用原有自然滚动方向。
            .deltaX = phase == WHEEL_UPDATE ? -event.scrollingDeltaX : 0,
            .deltaY = phase == WHEEL_UPDATE ? -event.scrollingDeltaY : 0,
            .timestamp = event.timestamp,
            .x = gestureX,
            .y = gestureY,
        };
        if (napi_call_threadsafe_function(wheelCallback, wheel, napi_tsfn_nonblocking) == napi_ok) {
            if (phase == WHEEL_UPDATE) queuedUpdates++;
            return;
        }
        free(wheel);
    }
    inputDropped++;
}

/** 手指抬起但还没有惯性事件时，延迟结束同一手势，给系统 momentum 留出到达时间。 */
static void schedule_gesture_end(uint64_t token) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(50 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{
        if (token != gestureToken || !preciseGesture) return;
        preciseGesture = false;
        PreciseWheel *wheel = malloc(sizeof(*wheel));
        if (!wheel) {
            inputDropped++;
            return;
        }
        *wheel = (PreciseWheel){
            .generation = generation,
            .phase = WHEEL_END,
            .momentum = false,
            .timestamp = [NSProcessInfo processInfo].systemUptime,
            .x = gestureX,
            .y = gestureY,
        };
        if (napi_call_threadsafe_function(wheelCallback, wheel, napi_tsfn_nonblocking) != napi_ok) {
            free(wheel);
            inputDropped++;
        }
    });
}

static napi_value start(napi_env env, napi_callback_info info) {
    napi_value args[6], result;
    size_t argc = 6, length = 0;
    void *bytes = NULL;
    bool isBuffer = false;
    double values[4];
    napi_get_cb_info(env, info, &argc, args, NULL, NULL);
    if (argc != 6 || ![NSThread isMainThread]
        || napi_is_buffer(env, args[0], &isBuffer) != napi_ok || !isBuffer
        || napi_get_buffer_info(env, args[0], &bytes, &length) != napi_ok || length != sizeof(void *)) {
        napi_throw_error(env, NULL, "Invalid trackpad window handle");
        return NULL;
    }
    napi_valuetype callbackType;
    if (napi_typeof(env, args[5], &callbackType) != napi_ok || callbackType != napi_function) {
        napi_throw_error(env, NULL, "Invalid trackpad callback");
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
        napi_value resource;
        napi_create_string_utf8(env, "pmd-trackpad", NAPI_AUTO_LENGTH, &resource);
        if (napi_create_threadsafe_function(env, args[5], NULL, resource, WHEEL_QUEUE_LIMIT, 1,
                                           NULL, NULL, NULL, dispatch_wheel, &wheelCallback) != napi_ok) {
            stop_filter();
            napi_throw_error(env, NULL, "Trackpad callback unavailable");
            return NULL;
        }
        napi_unref_threadsafe_function(env, wheelCallback);
        physicalEvents = momentumForwarded = endedEvents = inputDropped = 0;
        monitor = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskScrollWheel handler:^NSEvent *(NSEvent *event) {
            NSView *current = targetView;
            if (!current || !current.window.isKeyWindow) return event;
            if (event.momentumPhase != NSEventPhaseNone) {
                // 系统惯性是同一精确手势的延续；其它窗口的惯性不接管。
                if (event.window != nil && event.window != current.window) return event;
                bool modified = (event.modifierFlags & (NSEventModifierFlagControl | NSEventModifierFlagCommand)) != 0;
                if (!pmd_forward_trackpad_momentum(true, true, preciseGesture, modified, event.momentumPhase)) {
                    if (preciseGesture && modified) {
                        submit_wheel(event, WHEEL_CANCEL, true);
                        preciseGesture = false;
                    }
                    return event;
                }
                gestureToken++;
                if (event.momentumPhase & (NSEventPhaseEnded | NSEventPhaseCancelled)) {
                    submit_wheel(event, (event.momentumPhase & NSEventPhaseCancelled) ? WHEEL_CANCEL : WHEEL_END, true);
                    preciseGesture = false;
                    return nil;
                }
                momentumForwarded++;
                if (event.scrollingDeltaX != 0 || event.scrollingDeltaY != 0) {
                    submit_wheel(event, WHEEL_UPDATE, true);
                }
                return nil;
            }
            if (event.window != current.window) return event;
            NSPoint point = [current convertPoint:event.locationInWindow fromView:nil];
            // Chromium client rect 使用左上角原点；原生 NSView 可能不 flipped。
            if (!current.isFlipped) point.y = NSHeight(current.bounds) - point.y;
            bool inside = NSPointInRect(point, pictureBounds);
            bool modified = (event.modifierFlags & (NSEventModifierFlagControl | NSEventModifierFlagCommand)) != 0;
            if (inside && !modified) {
                physicalEvents++;
                if (event.phase & (NSEventPhaseEnded | NSEventPhaseCancelled)) endedEvents++;
            }
            const NSEventPhase phase = event.phase;
            if (phase & (NSEventPhaseEnded | NSEventPhaseCancelled)) {
                if (!preciseGesture) return event;
                if ((phase & NSEventPhaseCancelled) || modified) {
                    gestureToken++;
                    submit_wheel(event, WHEEL_CANCEL, false);
                    preciseGesture = false;
                    return modified ? event : nil;
                }
                // 手指抬起先不结束：50ms 内没有系统惯性再补发结束。
                schedule_gesture_end(++gestureToken);
                return nil;
            }
            // 普通滚轮、无 phase 的精确鼠标仍交给 Chromium。
            if (!event.hasPreciseScrollingDeltas) return event;
            if (modified) {
                if (preciseGesture) submit_wheel(event, WHEEL_CANCEL, false);
                preciseGesture = false;
                gestureToken++;
                return event; // Ctrl/Cmd 缩放也保留给 Chromium。
            }
            if (phase & NSEventPhaseBegan) {
                if (preciseGesture) submit_wheel(event, WHEEL_CANCEL, false);
                preciseGesture = false;
                gestureToken++;
                if (!inside) return event;
                preciseGesture = true;
                gestureX = (point.x - NSMinX(pictureBounds)) / NSWidth(pictureBounds);
                gestureY = (point.y - NSMinY(pictureBounds)) / NSHeight(pictureBounds);
            } else if (!preciseGesture || !(phase & NSEventPhaseChanged)) {
                return event;
            }
            if (event.scrollingDeltaX != 0 || event.scrollingDeltaY != 0) submit_wheel(event, WHEEL_UPDATE, false);
            return nil;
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
    field(env, result, "momentumForwarded", momentumForwarded);
    field(env, result, "endedEvents", endedEvents);
    field(env, result, "inputDropped", inputDropped);
    return result;
}

NAPI_MODULE_INIT() {
    napi_property_descriptor methods[] = {
        {"start", NULL, start, NULL, NULL, NULL, napi_default, NULL},
        {"stop", NULL, stop, NULL, NULL, NULL, napi_default, NULL},
        {"stats", NULL, stats, NULL, NULL, NULL, napi_default, NULL},
    };
    napi_define_properties(env, exports, 3, methods);
    field(env, exports, "apiVersion", 3);
    napi_add_env_cleanup_hook(env, cleanup, NULL);
    return exports;
}
