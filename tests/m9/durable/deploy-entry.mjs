// M9 §6.4 deploy shape: each bundle ships as a Text module of the Worker script
// (Cloudflare refuses a text binding over 5.1 kB, CHIS-84 #1) and gets its own
// SQLite Durable Object class. This is the deployer's whole entry module.
import dcf from "./dcf.bundle.json";
import freight from "./freight.bundle.json";
import { facadeClass, router } from "./worker.mjs";

export const FacadeDcf = facadeClass(dcf);
export const FacadeFreight = facadeClass(freight);
export default router({ dcf: "DCF", freight: "FREIGHT" });
