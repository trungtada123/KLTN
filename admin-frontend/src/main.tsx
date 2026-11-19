import React from "react";
import ReactDOM from "react-dom/client";
import {useEffect,useState} from "react";
import {QueryClient,QueryClientProvider} from "@tanstack/react-query";
import {BrowserRouter} from "react-router";
import {Moon,Sun,ShieldCheck} from "lucide-react";
import {AstroFiLogo} from "../../frontend/src/components/AstroFiLogo";
import {AdminPage} from "./features/AdminPage";
import "../../frontend/src/styles/global.css";
import "../../frontend/src/styles/concept-a.css";
import "../../frontend/src/styles/concept-pages.css";
import "../../frontend/src/styles/workspace.css";
import "./styles/admin.css";

const cache=new QueryClient({defaultOptions:{queries:{retry:false,gcTime:0}}});
function AdminApp(){
  const [theme,setTheme]=useState(()=>document.documentElement.dataset.theme==='dark'?'dark':'light');
  useEffect(()=>{document.documentElement.dataset.theme=theme;document.title="Quản trị dữ liệu · Astro Fi Admin";try{localStorage.setItem('astrofi_admin_theme',theme)}catch{/* optional preference */}},[theme]);
  return <div className="admin-site"><a href="#admin-content" className="skip-link">Đi tới nội dung</a><header className="admin-site-header"><a href="/" className="admin-site-brand"><AstroFiLogo size={32}/><span>Astro Fi <b>Admin</b><small>Không gian vận hành dữ liệu</small></span></a><span className="admin-site-private"><ShieldCheck size={16}/> Chỉ dành cho người vận hành</span><button className="admin-site-theme" aria-label={`Chuyển sang giao diện ${theme==='light'?'tối':'sáng'}`} onClick={()=>setTheme(theme==='light'?'dark':'light')}>{theme==='light'?<Moon size={18}/>:<Sun size={18}/>}</button></header><div id="admin-content" tabIndex={-1}><AdminPage/></div><footer className="admin-site-footer">Astro Fi Admin · Website quản trị độc lập</footer></div>;
}
ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode><QueryClientProvider client={cache}><BrowserRouter><AdminApp/></BrowserRouter></QueryClientProvider></React.StrictMode>);
