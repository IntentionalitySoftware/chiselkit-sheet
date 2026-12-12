import {DurableObject} from "cloudflare:workers";
import module from "./facade.wasm";

export class FacadeObject extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.call = sessions(module);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS source(id INTEGER PRIMARY KEY, base TEXT, file BLOB)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
  }

  dispatch(packet) {
    const {save} = packet;
    if (save === "restore") {
      const row = this.sql.exec("SELECT * FROM source").one();
      const deltas = this.sql.exec("SELECT delta FROM journal ORDER BY seq").toArray()
        .map(({delta}) => JSON.parse(delta));
      return this.call({request: JSON.stringify({op:"restore", base:JSON.parse(row.base), deltas}),
                        file: new Uint8Array(row.file)});
    }
    if (save === "defaults") {
      const q = JSON.parse(packet.request);
      packet.request = JSON.stringify({...q, ...JSON.parse(this.env.HOST)});
    }
    const response = this.call(packet);
    if (!save || save === "defaults" || !response.result?.ok) return response;
    const {base, delta} = response.result.ok;
    if (save === "base") {
      this.sql.exec("INSERT INTO source VALUES(1,?,?)", JSON.stringify(base),
                    new Uint8Array(packet.file).buffer);
    } else {
      try {
        this.ctx.storage.transactionSync(() => {
          this.sql.exec("INSERT INTO journal(delta) VALUES(?)", JSON.stringify(delta));
          if (save === "fail") throw Error("injected append failure");
        });
      } catch (e) {
        if (e.message !== "injected append failure") throw e;
        return {aborted:true};
      }
    }
    return response;
  }
}

export default {
  async fetch(request, env) {
    const book = env.FACADE.getByName("m8");
    return Response.json(await book.dispatch(await request.json()));
  },
};
