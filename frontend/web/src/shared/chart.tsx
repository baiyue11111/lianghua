import {useEffect, useEffectEvent, useRef, useState} from 'react';
import type {ECharts, EChartsCoreOption} from 'echarts/core';

export default function Chart({option, height = 300}: {option: EChartsCoreOption; height?: number | string}) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<ECharts | null>(null);
  const [failed, setFailed] = useState(false);
  const draw = useEffectEvent(() => chart.current?.setOption(option, true));

  useEffect(() => {
    const node = host.current!;
    const observer = new ResizeObserver(() => {
      const view = chart.current;
      if (view && (view.getWidth() !== node.clientWidth || view.getHeight() !== node.clientHeight)) view.resize();
    });
    let active = true;
    import('./echarts').then(({init}) => {
      if (!active) return;
      chart.current = init(node);
      observer.observe(node);
      draw();
    }).catch(() => { if (active) setFailed(true); });
    return () => {
      active = false;
      observer.disconnect();
      chart.current?.dispose();
      chart.current = null;
    };
  }, []);
  useEffect(() => { draw(); }, [option]);

  return <div ref={host} style={{height}}>{failed && <span role="alert">图表加载失败</span>}</div>;
}
