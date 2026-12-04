import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { FastApiOperationsClient } from "./operations/api";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode><App operations={new FastApiOperationsClient()} /></StrictMode>,
);
