// X/Twitter reads twitter:image: reuse the league preview card. (Next requires route config
// such as `revalidate` to be declared here, not re-exported.)
export { default, alt, size, contentType } from "./opengraph-image";
export const revalidate = 900;
