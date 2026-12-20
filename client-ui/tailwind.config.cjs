module.exports = {
  content: [
    "./index.html", "./src/**/*.{ts,tsx}",
    "../aist/templates/aist/public_shell.html",
    "../aist/templates/aist/error.html",
    "../aist/templates/aist/sso/*.html",
  ],
  theme: { extend: require("./src/portalTheme.json") },
  plugins: [],
};
