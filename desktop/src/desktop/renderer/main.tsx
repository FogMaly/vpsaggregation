import { render } from "preact";
import { DesktopApp } from "./DesktopApp.js";

const root = document.getElementById("root");
if (root) {
  render(<DesktopApp />, root);
}
