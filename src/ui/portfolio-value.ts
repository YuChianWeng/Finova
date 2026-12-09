import {esc,ic} from '../lib/dom';
import {moneyTone,plain,sign} from '../lib/money';
import type {PortfolioValue} from '../types/portal';

const labels: Record<PortfolioValue['state'], string> = {
  live: '盤中報價',
  delayed: '延遲報價估算',
  recent: '最近成交價估算',
  close: '收盤價估算',
  stale: '含較舊報價',
  partial: '部分持倉缺少行情，僅加總可估值部分',
  unpriced: '目前沒有可用行情',
  empty: '看盤尚無證券庫存',
  unavailable: '暫時無法讀取看盤市值',
};

export function portfolioValueContent(value: PortfolioValue|null, online: boolean, failed: boolean) {
  if (!online || failed) value=null;
  const message = !online ? '連線後可查閱市值' : failed ? labels.unavailable : value ? labels[value.state] : '正在讀取看盤市值…';
  const stamp = value?.as_of?.replace('T', ' ').slice(0, 19);
  const amount = value?.amount;
  const percent = (label:string, rate:string|null|undefined) => `<span>${label} <strong class="num ${moneyTone(rate)}">${rate == null ? '—' : `${sign(rate)>0?'+':''}${esc(rate.replace('-', '−'))}%`}</strong></span>`;
  return `<span class="cat-ic">${ic('chart')}</span><span class="tx-m"><b>證券戶市值</b><span class="tx-s">TWD · ${message}${stamp ? ` · 行情截至 ${esc(stamp)}（台北）` : ''}</span>
    ${amount==null?'':`<span class="portfolio-rates">${percent('未實現報酬率',value?.unrealized_pct)}${percent('今日漲跌幅',value?.day_pct)}</span>`}</span>
    <strong class="num account-amount ${moneyTone(amount)}">${amount==null?'—':`NT$ ${plain(amount,'TWD',2)}`}</strong>`;
}

export function portfolioValueRow(value: PortfolioValue|null, online: boolean, failed: boolean) {
  return `<div class="acc-row portfolio-row" id="portfolio-value">${portfolioValueContent(value, online, failed)}</div>`;
}
