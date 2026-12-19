import { createElement } from "react";
import { Wordmark as BrandWordmark } from "../brand/Wordmark";

interface PanelWordmarkProps {
  height: number;
  working?: boolean;
  reactive?: boolean;
  fluid?: boolean;
}

// Keep the logo still inside the website's embedded demo panel without changing
// the real Fontcel app or the website's own header wordmark.
export function Wordmark({ height, fluid }: PanelWordmarkProps) {
  return createElement(BrandWordmark, { height, fluid });
}
