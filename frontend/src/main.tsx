import React from "react";
import ReactDOM from "react-dom/client";

import { App } from "./app/App";
import "./styles/global.css";
import "./styles/concept-a.css";
import "./styles/concept-pages.css";
import "./styles/concept-chat.css";
import "./styles/concept-connections.css";
import "./styles/workspace.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
