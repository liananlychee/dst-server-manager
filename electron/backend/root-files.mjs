import fs from "node:fs";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import path from "node:path";
import { quote, rootCommand } from "./root-runtime.mjs";

/** root 存档通过独立 SSH 流传输，取消只关闭该流，不断开管理会话。 */
export function openRootFiles(conn) {
  let active=null,ended=false;
  function copy(operation,local,remote,options,callback) {
    if(ended)return callback(Error("传输通道已关闭"));
    if(active)return callback(Error("已有传输正在进行"));
    const job={stream:null,file:null,done:false};active=job;
    const finish=error=>{if(job.done)return;job.done=true;if(active===job)active=null;callback(error);};
    let command = rootCommand(operation, remote);
    if (operation === "read" && options?.legacyBackup) {
      const filename = path.posix.basename(remote);
      const read = 'exec python3 -I "$HOME/.dst-panel/dst_agent.py" read-legacy-backup ' + quote(filename);
      command = rootCommand("shell", Buffer.from(read).toString("base64"));
    }
    conn.exec(command,(error,stream)=>{
      if(error)return finish(error);
      job.stream=stream;
      if(ended){stream.close();return finish(Error("已取消文件传输"));}
      let stderr="",total=0;
      stream.stderr.on("data",chunk=>{stderr=(stderr+chunk).slice(-4000);});
      const exit=new Promise((resolve,reject)=>{
        stream.once("error",reject);
        stream.once("close",code=>code===0?resolve():reject(Error(stderr||"root 文件传输失败")));
      });
      const expected=options?.expectedSize || (operation==="write"?fs.statSync(local).size:0);
      const counter=new Transform({transform(chunk,_encoding,next){total+=chunk.length;options?.step?.(total,chunk.length,expected||total);next(null,chunk);}});
      let transfer;
      if(operation==="write"){
        job.file=fs.createReadStream(local);stream.on("data",()=>{});
        transfer=pipeline(job.file,counter,stream);
      }else{
        job.file=fs.createWriteStream(local,{mode:options?.mode||0o600});
        transfer=pipeline(stream,counter,job.file);
      }
      Promise.all([transfer,exit]).then(()=>finish(),error=>{stream.close();job.file.destroy();finish(error);});
    });
  }
  return {
    fastPut(source,destination,options,callback){copy("write",source,destination,options,callback);},
    fastGet(source,destination,options,callback){copy("read",destination,source,options,callback);},
    end(){ended=true;if(active){active.stream?.close();active.file?.destroy(Error("已取消文件传输"));}},
  };
}
