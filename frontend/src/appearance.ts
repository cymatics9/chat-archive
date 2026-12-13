// The mode controls lightness. A theme supplies three seeds; chart overrides
// live separately so trying another theme never discards a hand-picked series.
export type Mode = "light" | "dark";
export type Seeds = { primary: string; secondary: string; tint: string };
export const presets = [
  ["classic", "经典灰", "#4a4a4a", "#999999", "#d9d9d9"],
  ["ocean", "晴空", "#3269d8", "#3e9bc3", "#77aafa"],
  ["jade", "青瓷", "#127e75", "#52ab87", "#6dc2ad"],
  ["lilac", "紫藤", "#7653c9", "#a480db", "#b29be6"],
  ["rose", "蔷薇", "#bd496d", "#d77d89", "#e892ac"],
  ["sand", "燕麦", "#936135", "#c29462", "#d2a36c"],
  ["apricot", "海蓝杏橙", "#215ec3", "#e87f30", "#8eaff1"],
  ["melon", "翡翠西柚", "#007d74", "#e46165", "#68bba3"],
  ["citrus", "蓝莓柠檬", "#6046c4", "#dda119", "#a997ed"],
  ["berry", "莓果薄荷", "#b5326c", "#199d98", "#e98dad"],
  ["lagoon", "靛青青柠", "#3c46af", "#82ac27", "#8d9de5"],
  ["clay", "陶土湖蓝", "#bb4d33", "#1788ac", "#e29c7d"],
].map(([id,name,primary,secondary,tint])=>({id,name,primary,secondary,tint}));

export const pieNames = {
  text:"文本", image:"图片", voice:"语音", video:"视频", sticker:"表情",
  file:"文件", link:"链接和卡片", forward:"合并转发", system:"系统通知", other:"其他"
};
export const chartLabels = {
  calendar:"按日热力图", week:"时段热力图", hours:"24 小时活跃分布",
  daily:"日活跃趋势", monthly:"月度消息趋势", words:"高频词", speakers:"发言排行",
  ranking:"群聊互动排行", links:"星图连线", timeline:"星图时间轴", member:"个人发言时段",
  wxMonth:"微信 · 月度", qqMonth:"QQ · 月度", wxHour:"微信 · 时段", qqHour:"QQ · 时段",
  ...pieNames
};
export const seedLabels = {primary:"主题色", secondary:"搭配色", tint:"背景色调"};
export type ChartKey = keyof typeof chartLabels;
export type ColorKey = ChartKey | keyof Seeds;
export type Overrides = Partial<Record<ChartKey,string>>;
export type Appearance = { preset: string; custom?: Seeds; light: Overrides; dark: Overrides };
export const defaultAppearance:Appearance = {preset:"classic",light:{},dark:{}};
export const chartKeys = Object.keys(chartLabels) as ChartKey[];
export const seedKeys = Object.keys(seedLabels) as (keyof Seeds)[];
export const validHex = (v:unknown):v is string => typeof v==="string" && /^#[0-9a-f]{6}$/i.test(v);

export function parseAppearance(raw:unknown):Appearance {
  if (!raw || typeof raw!=="object") return defaultAppearance;
  const a = raw as Partial<Appearance>;
  const pick = (obj?:Overrides) => {
    const result:Overrides={};
    for (const k of chartKeys) if (validHex(obj?.[k])) result[k]=obj[k];
    return result;
  };
  const custom=a.custom && seedKeys.every(k=>validHex(a.custom?.[k]))
    ? {primary:a.custom.primary,secondary:a.custom.secondary,tint:a.custom.tint} : undefined;
  const preset=a.preset==="custom" && custom ? "custom" : presets.find(p=>p.id===a.preset)?.id || "classic";
  return {preset,custom,light:pick(a.light),dark:pick(a.dark)};
}

export function seeds(a:Appearance):Seeds {
  return (a.preset==="custom" && a.custom) || presets.find(p=>p.id===a.preset) || presets[0];
}
export function editColor(a:Appearance, mode:Mode, key:ColorKey, value:string):Appearance {
  if (key in seedLabels) {
    const {primary,secondary,tint}=seeds(a);
    return {...a,preset:"custom",custom:{primary,secondary,tint,[key]:value}};
  }
  return {...a,[mode]:{...a[mode],[key]:value}};
}

export function rgb(hex:string) {
  return [1,3,5].map(i=>parseInt(hex.slice(i,i+2),16));
}
export function toHex(values:number[]) {
  return "#"+values.map(v=>Math.round(Math.max(0,Math.min(255,v))).toString(16).padStart(2,"0")).join("");
}
export function mix(a:string,b:string,p:number) {
  const end=rgb(b);
  return toHex(rgb(a).map((v,i)=>v*(1-p)+end[i]*p));
}
function luminance(hex:string) {
  return rgb(hex).reduce((sum,v,i)=>{
    const n=v/255;
    return sum+[.2126,.7152,.0722][i]*(n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
  },0);
}
export function ink(hex:string) {return luminance(hex)>.179?"#000000":"#ffffff"}
function readable(hex:string,dark:boolean) {
  let out=hex;
  for(let i=0;i<18 && (dark?luminance(out)<.37:luminance(out)>.22);i++){
    out=mix(out,dark?"#ffffff":"#101018",.1);
  }
  return out;
}

export function makePalette(a:Appearance, mode:Mode) {
  const dark=mode==="dark", plain=a.preset==="classic";
  const {primary,secondary,tint}=seeds(a);
  const paper=dark?"#202020":"#ffffff";
  const canvas=plain?paper:mix(paper,tint,dark ? .065 : .046);
  const surface=(light:string,night:string,amount:number)=>mix(dark?night:light,tint,plain?0:amount);
  const sidebar=surface("#f8f8f8","#181818",dark ? .094 : .14);
  const raised=surface("#ffffff","#2b2b2b",.07);
  const rail=surface("#f3f3f3","#141414",dark ? .13 : .24);
  const primaryInk=readable(primary,dark), secondaryInk=readable(secondary,dark);
  const accent=plain?(dark?"#e5e5e5":"#242424"):primaryInk;
  const pick=(one:string,two:string)=>dark?two:one;
  const first=plain?pick("#4675d0","#8eaef5"):primaryInk;
  const second=plain?pick("#128878","#61c6ac"):secondaryInk;
  const third=plain?pick("#8166bd","#b6a1ee"):readable(mix(primary,secondary,.46),dark);
  const colors:Record<ChartKey,string>={
    calendar:first, week:second, hours:first, daily:second, monthly:second,
    words:third, speakers:first, ranking:first, links:first, timeline:second, member:first,
    wxMonth:second, qqMonth:first, wxHour:second, qqHour:first,
    text:first,image:second,voice:pick("#d18b35","#eab265"),video:pick("#865bc0","#b097ef"),
    sticker:pick("#cf657d","#e987a2"), file:pick("#3387a1","#68bdd4"),
    link:pick("#ac5d38","#d78e6c"),forward:pick("#759841","#b6d37b"),
    system:pick("#758097","#a4adbf"),other:pick("#a49aa8","#bca7be"),
    ...a[mode]
  };
  const vars:Record<string,string> = {
    "--ui-accent":accent, "--ui-secondary":plain?pick("#555555","#cbcbcb"):secondaryInk,
    "--chart-empty":mix(canvas,first,dark ? .11 : .085),
  };
  for(const key of chartKeys) vars["--chart-"+key]=colors[key];
  if(!plain) Object.assign(vars,{
    "--surface-chrome":canvas, "--surface-canvas":canvas, "--surface-rail":rail,
    "--surface-sidebar":sidebar,"--surface-elevated":raised,
    "--surface-overlay":canvas+"f0",
    "--surface-subtle":surface("#f1f1f1","#262626",.12),
    "--surface-hover":mix(canvas,accent,dark ? .14 : .11),
    "--surface-selected":mix(canvas,accent,dark ? .24 : .19),
    "--surface-selected-hover":mix(canvas,accent,dark ? .32 : .26),
    "--btn-primary-bg":primary,"--btn-primary-text":ink(primary),
    "--btn-primary-hover":mix(primary,ink(primary)==="#ffffff"?"#000000":"#ffffff",.12),
    "--btn-secondary-bg":mix(canvas,secondary,.14),
    "--btn-secondary-hover":mix(canvas,secondary,.24),
    "--check-accent":accent,"--ring-focus":accent,
    "--tooltip-bg":mix(dark?"#353535":"#232323",primary,.14),
  });
  return {
    colors, vars, canvas, sidebar, rail,
    text:pick("#323438","#d4d4d4"), mutedText:pick("#63666f","#b0b0b4"),
    axisLine:pick("#00000022","#ffffff26"),splitLine:pick("#0000000e","#ffffff12"),
    tooltipBg:raised, tooltipBorder:pick("#00000014","#ffffff16"),tooltipText:pick("#1a1a1a","#f0f0f0"),
  };
}

export function pieColor(colors:Record<ChartKey,string>, key:string) {
  return Object.hasOwnProperty.call(pieNames,key) ? colors[key as keyof typeof pieNames] : colors.other;
}
