import {use as register} from 'echarts/core';
import {BarChart, CandlestickChart, LineChart} from 'echarts/charts';
import {
  AxisPointerComponent, DataZoomComponent, GridComponent,
  LegendComponent, TooltipComponent,
} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
register([
  LineChart, BarChart, CandlestickChart,
  GridComponent, TooltipComponent, LegendComponent,
  DataZoomComponent, AxisPointerComponent,
  CanvasRenderer,
]);
export {init} from 'echarts/core';
