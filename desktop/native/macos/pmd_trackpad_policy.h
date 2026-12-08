#pragma once
#include <stdbool.h>

/* 系统惯性是同一精确手势的延续：只转发已捕获手势的 momentum 事件。
 * 普通鼠标滚轮的 phase/momentumPhase 均为 0，必须保留；不按 delta 大小猜测。 */
static inline bool pmd_forward_trackpad_momentum(bool enabled, bool target_window,
                                                 bool gesture_open, bool modified,
                                                 unsigned long momentum_phase) {
    return enabled && target_window && gesture_open && !modified && momentum_phase != 0;
}
