/**
 * 预览标注层：透明画布覆盖在图片上，用归一化坐标绘制箭头与画框。
 *
 * 画布不保存已提交的标注（由 PreviewOverlay 持有形状列表），只在编辑态维护
 * 正在拖拽的草稿；提交时交给上层追加，撤销/清空因此只是数组操作。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import {
  ANNOTATION_COLORS,
  ANNOTATION_TOOLS,
  clampUnit,
  exportScale,
  isMeaningfulShape,
  normalizeShape,
  renderAnnotations,
  type AnnotationShape,
  type AnnotationTool,
} from "./annotate";

/** 导出标注图时允许的最长边（像素）；超出时等比缩小，避免合成图占用过多内存。 */
const MAX_EXPORT_EDGE = 8192;

/** 画布像素比上限：更高的 dpr 只会增加内存，肉眼收益很小。 */
const MAX_PIXEL_RATIO = 2;

interface AnnotationCanvasProps {
  /** 已提交的标注。 */
  shapes: readonly AnnotationShape[];
  tool: AnnotationTool;
  color: string;
  /** 只在编辑态接收指针事件并绘制草稿。 */
  editing: boolean;
  onCommit: (shape: AnnotationShape) => void;
}

/**
 * 画布尺寸必须跟随图片的实际显示尺寸（布局 px），并把坐标统一成 0..1：
 * 图片处于缩放/平移的 transform 内，getBoundingClientRect() 已经包含变换，
 * 因此比例换算天然兼容缩放，不需要反向推导 transform。
 */
export function AnnotationCanvas({ shapes, tool, color, editing, onCommit }: AnnotationCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const draftRef = useRef<AnnotationShape | null>(null);
  const [draft, setDraft] = useState<AnnotationShape | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });

  useEffect(() => {
    const canvas = canvasRef.current;
    if (canvas === null) {
      return;
    }
    const measure = () => {
      const rect = canvas.getBoundingClientRect();
      setSize({ width: rect.width, height: rect.height });
    };
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (canvas === null) {
      return;
    }
    const cssWidth = Math.max(1, Math.round(size.width));
    const cssHeight = Math.max(1, Math.round(size.height));
    const ratio = Math.min(MAX_PIXEL_RATIO, Math.max(1, window.devicePixelRatio || 1));
    const pixelWidth = Math.max(1, Math.round(cssWidth * ratio));
    const pixelHeight = Math.max(1, Math.round(cssHeight * ratio));
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
    const context = canvas.getContext("2d");
    if (context === null) {
      return;
    }
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.clearRect(0, 0, pixelWidth, pixelHeight);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    const list = draft === null ? shapes : [...shapes, draft];
    renderAnnotations(context, list, cssWidth, cssHeight);
  }, [draft, shapes, size]);

  /* 退出编辑态时丢弃未完成的草稿，避免 Esc 之后留下半个箭头。 */
  useEffect(() => {
    if (editing) {
      return;
    }
    draftRef.current = null;
    setDraft(null);
  }, [editing]);

  const pointFromEvent = useCallback((event: ReactPointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (canvas === null) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: clampUnit((event.clientX - rect.left) / rect.width),
      y: clampUnit((event.clientY - rect.top) / rect.height),
    };
  }, []);

  const handlePointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!editing || event.button !== 0) return;
    const point = pointFromEvent(event);
    if (point === null) return;
    event.preventDefault();
    event.stopPropagation();
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // 某些指针类型不支持捕获；退化为普通拖拽。
    }
    const shape: AnnotationShape = { tool, color, x0: point.x, y0: point.y, x1: point.x, y1: point.y };
    draftRef.current = shape;
    setDraft(shape);
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const current = draftRef.current;
    if (current === null) return;
    const point = pointFromEvent(event);
    if (point === null) return;
    event.preventDefault();
    event.stopPropagation();
    const next: AnnotationShape = { ...current, x1: point.x, y1: point.y };
    draftRef.current = next;
    setDraft(next);
  };

  const finishDraft = (event: ReactPointerEvent<HTMLCanvasElement>, commit: boolean) => {
    const current = draftRef.current;
    if (current === null) return;
    draftRef.current = null;
    setDraft(null);
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      // 捕获已释放时忽略。
    }
    if (!commit || !isMeaningfulShape(current)) return;
    onCommit(normalizeShape(current));
  };

  return (
    <canvas
      ref={canvasRef}
      className={"preview-annotate-canvas" + (editing ? " is-editing" : "")}
      aria-hidden="true"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={(event) => finishDraft(event, true)}
      onPointerCancel={(event) => finishDraft(event, false)}
    />
  );
}

/**
 * 把已提交的标注烧进原图并返回 PNG data URL。
 *
 * 使用显示中的 <img>（调用方需给图片设 crossOrigin="anonymous"，预览协议带
 * Access-Control-Allow-Origin），这样画布不会被跨源污染，toDataURL 可用；
 * 导出按原图分辨率（最长边超过 MAX_EXPORT_EDGE 时等比缩小）。
 */
export function composeAnnotatedPng(image: HTMLImageElement, shapes: readonly AnnotationShape[]): string | null {
  const width = image.naturalWidth;
  const height = image.naturalHeight;
  if (width <= 0 || height <= 0) return null;
  try {
    const scale = exportScale(width, height, MAX_EXPORT_EDGE);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext("2d");
    if (context === null) return null;
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    renderAnnotations(context, shapes, canvas.width, canvas.height);
    return canvas.toDataURL("image/png");
  } catch {
    /* 跨源污染或编码失败时返回 null，由调用方回退到复制原图。 */
    return null;
  }
}

interface AnnotationToolbarProps {
  tool: AnnotationTool;
  color: string;
  shapeCount: number;
  onToolChange: (tool: AnnotationTool) => void;
  onColorChange: (color: string) => void;
  onUndo: () => void;
  onClear: () => void;
  onDone: () => void;
}

/** 编辑态工具栏：工具、基础色、撤销/清空/完成（完成即复制，不再单设复制按钮）。 */
export function AnnotationToolbar({
  tool,
  color,
  shapeCount,
  onToolChange,
  onColorChange,
  onUndo,
  onClear,
  onDone,
}: AnnotationToolbarProps) {
  return (
    <div className="annotation-bar" role="toolbar" aria-label="图片标注">
      <div className="annotation-tools" role="group" aria-label="标注工具">
        {ANNOTATION_TOOLS.map((candidate) => (
          <button
            key={candidate.id}
            type="button"
            className={"annotation-tool" + (tool === candidate.id ? " is-active" : "")}
            aria-pressed={tool === candidate.id}
            onClick={() => onToolChange(candidate.id)}
          >
            {candidate.label}
          </button>
        ))}
      </div>
      <div className="annotation-colors" role="group" aria-label="标注颜色">
        {ANNOTATION_COLORS.map((candidate) => (
          <button
            key={candidate.id}
            type="button"
            className={"annotation-color" + (color === candidate.value ? " is-active" : "")}
            style={{ backgroundColor: candidate.value }}
            aria-label={"标注颜色：" + candidate.label}
            aria-pressed={color === candidate.value}
            onClick={() => onColorChange(candidate.value)}
          />
        ))}
      </div>
      <button type="button" className="annotation-action" onClick={onUndo} disabled={shapeCount === 0}>
        撤销
      </button>
      <button type="button" className="annotation-action" onClick={onClear} disabled={shapeCount === 0}>
        清空
      </button>
      <button type="button" className="annotation-action is-primary" onClick={onDone}>
        完成
      </button>
    </div>
  );
}
