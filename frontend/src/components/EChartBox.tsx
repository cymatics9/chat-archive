import { useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import { useTheme } from "../theme";

let globalChartSeq = 0;

interface EChartBoxProps {
  option: echarts.EChartsCoreOption;
  height?: number | string;
  bindChart?: (chart: echarts.ECharts) => () => void;
  onChartClick?: (params: any) => void;
  testId?: string;
}

export function EChartBox({ option, height = 280, onChartClick, testId, bindChart }: EChartBoxProps) {
  const elRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const clickRef = useRef(onChartClick);
  clickRef.current = onChartClick;

  const { palette, panel } = useTheme();
  const editingColors = Boolean(panel);

  const instanceIdRef = useRef<string>("");
  if (!instanceIdRef.current) {
    globalChartSeq += 1;
    instanceIdRef.current = `echart-${globalChartSeq}`;
  }

  const [reducedMotion, setReducedMotion] = useState<boolean>(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mql = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (ev: MediaQueryListEvent) => setReducedMotion(ev.matches);
    setReducedMotion(mql.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, []);

  // Initialize ECharts instance ONCE on mount and dispose ONLY on unmount (never on theme change)
  useEffect(() => {
    const el = elRef.current;
    if (!el) return;
    const chart = echarts.init(el);
    chartRef.current = chart;

    const onClick = (params: any) => {
      if (clickRef.current) {
        clickRef.current(params);
      }
    };
    chart.on("click", onClick);

    const onWinResize = () => chart.resize();
    window.addEventListener("resize", onWinResize);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(() => {
        chart.resize();
      });
      ro.observe(el);
    }

    return () => {
      chart.off("click", onClick);
      window.removeEventListener("resize", onWinResize);
      if (ro) ro.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  // Update chart option in place without re-initializing ECharts instance
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const raw: any = option || {};
    const themedOption: any = {
      // Do not replay the entrance animation on each pointer move in the color picker.
      animation: !reducedMotion && !editingColors,
      animationDuration: 260,
      animationDurationUpdate: 150,
      backgroundColor: "transparent",
      textStyle: { color: palette.text },
      ...raw,
      tooltip: raw.tooltip
        ? {
            backgroundColor: palette.tooltipBg,
            borderColor: palette.tooltipBorder,
            textStyle: { color: palette.tooltipText, fontSize: 12 },
            ...raw.tooltip,
          }
        : undefined,
    };
    if (raw.xAxis && !Array.isArray(raw.xAxis)) {
      themedOption.xAxis = {
        axisLabel: { color: palette.mutedText },
        axisLine: { lineStyle: { color: palette.axisLine } },
        splitLine: { lineStyle: { color: palette.splitLine } },
        ...raw.xAxis,
      };
    }
    if (raw.yAxis && !Array.isArray(raw.yAxis)) {
      themedOption.yAxis = {
        axisLabel: { color: palette.mutedText },
        axisLine: { lineStyle: { color: palette.axisLine } },
        splitLine: { lineStyle: { color: palette.splitLine } },
        ...raw.yAxis,
      };
    }
    chart.setOption(themedOption, { notMerge: true, lazyUpdate: true });
  }, [option, reducedMotion, palette, editingColors]);

  useEffect(() => {
    if (chartRef.current && bindChart) return bindChart(chartRef.current);
  }, [bindChart]);

  return (
    <div
      ref={elRef}
      data-testid={testId}
      data-chart-instance-id={instanceIdRef.current}
      style={{
        width: "100%",
        height,
        cursor: onChartClick ? "pointer" : "default",
      }}
    />
  );
}
