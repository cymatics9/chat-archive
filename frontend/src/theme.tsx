import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { makePalette, parseAppearance, type Appearance, type Mode, type ColorKey, type ChartKey } from "./appearance";

export type ThemeMode = "system" | Mode;
const MODE_KEY = "chat_archive_theme_mode";
const COLORS_KEY = "chat_archive_colors_v1";
function read(key:string) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function loadColors() {
  try {return parseAppearance(JSON.parse(read(COLORS_KEY) || "null"));}
  catch {return parseAppearance(null);}
}
function mode(v:unknown):ThemeMode { return v==="light" || v==="dark" ? v : "system"; }

export type PanelRequest={tab:"themes"|"charts"; key?:ColorKey; reveal?:ChartKey};
interface ThemeState {
  panel:PanelRequest|null;
  customize:(next:PanelRequest|null)=>void;
  themeMode:ThemeMode;
  resolvedTheme:Mode;
  setThemeMode:(next:ThemeMode)=>void;
  appearance:Appearance;
  palette:ReturnType<typeof makePalette>;
  preview:(value:Appearance|null)=>void;
  commit:(value:Appearance)=>void;
  saveError:boolean;
}
const ThemeContext=createContext<ThemeState | null>(null);

export function ThemeProvider({children}:{children:React.ReactNode}) {
  const [themeMode,setMode]=useState(()=>mode(read(MODE_KEY)));
  const [appearance,setAppearance]=useState(loadColors);
  const [draft,preview]=useState<Appearance|null>(null);
  const [panel,setPanel]=useState<PanelRequest|null>(null);
  const customize=useCallback((next:PanelRequest|null)=>{
    preview(null);
    setPanel(next);
  },[]);
  const [saveError,setError]=useState(false);
  const revision=useRef(0);
  const [systemDark,setSystemDark]=useState(()=>window.matchMedia("(prefers-color-scheme: dark)").matches);
  useEffect(()=>{
    const media=window.matchMedia("(prefers-color-scheme: dark)");
    const changed=()=>setSystemDark(media.matches);
    changed();
    media.addEventListener("change",changed);
    return ()=>media.removeEventListener("change",changed);
  },[]);

  // The app's local server can change ports. Electron preferences survive that change.
  useEffect(()=>{
    let live=true;
    window.desktopBridge?.getInfo().then(info=>{
      if(!live || revision.current) return;
      setMode(mode(info.themeMode));
      setAppearance(parseAppearance(info.appearance));
    }).catch(()=>{ if(live) setError(true); });
    return ()=>{live=false};
  },[]);

  const resolvedTheme:Mode=themeMode==="system"?(systemDark?"dark":"light"):themeMode;
  const palette=useMemo(()=>makePalette(draft || appearance,resolvedTheme),[draft,appearance,resolvedTheme]);
  useLayoutEffect(()=>{
    const root=document.documentElement;
    root.classList.toggle("dark",resolvedTheme==="dark");
    root.dataset.theme=resolvedTheme;
    root.dataset.themeMode=themeMode;
    const variables=Object.entries(palette.vars);
    for (const [key,v] of variables) root.style.setProperty(key,v);
    return ()=>{for(const [key] of variables)root.style.removeProperty(key);};
  },[palette,resolvedTheme,themeMode]);

  const persist=useCallback((m:ThemeMode,a:Appearance)=>{
    const request=++revision.current;
    setError(false);
    try {
      localStorage.setItem(MODE_KEY,m);
      localStorage.setItem(COLORS_KEY,JSON.stringify(a));
    } catch { if(!window.desktopBridge?.setTheme) setError(true); }
    window.desktopBridge?.setTheme?.(m,a,{
      light:makePalette(a,"light").canvas,dark:makePalette(a,"dark").canvas
    }).catch(()=>{if(revision.current===request)setError(true)});
  },[]);
  const setThemeMode=useCallback((m:ThemeMode)=>{
    preview(null); setMode(m); persist(m,appearance);
  },[appearance,persist]);
  const commit=useCallback((a:Appearance)=>{
    preview(null); setAppearance(a); persist(themeMode,a);
  },[themeMode,persist]);
  const value=useMemo(()=>({panel,customize,themeMode,resolvedTheme,setThemeMode,appearance,palette,preview,commit,saveError}),
    [panel,customize,themeMode,resolvedTheme,setThemeMode,appearance,palette,commit,saveError]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(){
  const context=useContext(ThemeContext);
  if (!context) throw new Error("ThemeProvider missing");
  return context;
}
