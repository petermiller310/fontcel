import editorNarrow from "./screens/editor-narrow.webp";
import editor from "./screens/editor.webp";

/** The editor with a whole font in it, small enough for the first screen. */
export function Glimpse() {
  return (
    <a className="glimpse" href="#demo">
      <picture>
        <source
          media="(max-width: 1100px)"
          srcSet={editorNarrow}
          width={1496}
          height={1006}
        />
        <img
          src={editor}
          width={1976}
          height={960}
          alt="The Fontcel editor with the font Franklin Sans: its letters in a grid, and the outline of the a with its points"
        />
      </picture>
    </a>
  );
}
