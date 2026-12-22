import { fileURLToPath } from "node:url";
import { globSync } from "glob";
import vuetify, { transformAssetUrls } from "vite-plugin-vuetify";

const contentRoot = fileURLToPath(new URL("./content/", import.meta.url));

const routes = globSync("**/*.md", { cwd: contentRoot }).map((file) => {
    const route = file
        .replace(/\\/g, "/")
        .replace(/\.md$/i, "")
        .split("/")
        .map((segment) => segment.replace(/^\d+\./, ""))
        .join("/");

    return `/${route}`;
});

export default defineNuxtConfig({
    ssr: true,
    build: {
        transpile: ["vuetify"]
    },
    modules: [
        (_options, nuxt) => {
            nuxt.hooks.hook("vite:extendConfig", (config) => {
                config.plugins ??= [];
                // @ts-expect-error
                config.plugins.push(vuetify({ autoImport: true }));
            });
        },
        "@nuxt/image",
        "@nuxt/fonts",
        "@nuxtjs/robots",
        "@nuxt/content",
        "@pinia/nuxt",
        "@nuxtjs/sitemap"
    ],
    devServer: {
        https: {
            key: "../dev/certs/key.pem",
            cert: "../dev/certs/cert.pem"
        }
    },
    fonts: {
        // Preserve the previous fail-soft behavior when external font providers fail.
        throwOnError: false,
        families: [
            {
                name: "Source Sans 3",
                weights: [400, 500, 600],
                styles: ["normal"],
                subsets: ["latin"],
                display: "swap"
            },
            {
                name: "Source Code Pro",
                weights: [400],
                styles: ["normal"],
                subsets: ["latin"],
                display: "swap"
            }
        ]
    },
    nitro: {
        prerender: {
            routes: [...routes]
        },
        routeRules: {
            "/**/*.wasm": {
                headers: {
                    "Content-Type": "application/wasm"
                }
            }
        }
    },
    image: {
        alias: {
            // TODO not working
            "shared-logos": "../ui/public/logo"
        }
    },
    vite: {
        vue: {
            template: {
                transformAssetUrls
            }
        },
        css: {
            preprocessorOptions: {
                scss: {}
            }
        }
    },
    content: {
        build: {
            markdown: {
                toc: { depth: 3 },
                highlight: {
                    theme: {
                        default: "github-light",
                        dark: "github-dark"
                    },
                    langs: ["bash", "yml", "json", "javascript", "ini"]
                }
            }
        }
    },

    site: {
        url: "https://xbat.dev"
    },

    router: {
        options: {
            scrollBehaviorType: "smooth"
        }
    },
    compatibilityDate: "2024-11-12"
});
