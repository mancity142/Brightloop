/* Vite resolves these at build time; TypeScript 7 refuses a side-effect
 * import it cannot resolve (TS2882), which broke `tsc -b` on the
 * @fontsource CSS imports in main.tsx and styles.css. */
declare module "*.css";
