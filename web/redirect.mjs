// Sends http://fontcel.com and www.fontcel.com to https://fontcel.com. The
// routes in wrangler.redirect.json keep every other request away from it.
export default {
  fetch(request) {
    const url = new URL(request.url);
    url.protocol = "https:";
    url.hostname = "fontcel.com";
    url.port = "";
    return Response.redirect(url.href, 301);
  },
};
