// Adds to genieacs-sim what the tests need and it does not have: it listens for
// connection requests, it answers Reboot, FactoryReset and Download, and it
// behaves like a real unit where the published one is kinder: passwords are
// never read back, and a factory reset restores the factory values. Test
// switches (GET on the connection-request port):
//   /control?drop=<Method>   obey the next such order, then lose the link
//   /control?download=fail   report every download as failed
//   /control?addfault=1      add the object, then fault the read of the new row
//   /control?mute=1|0        ignore connection requests
//   /control?reset=1         factory values and switches off
//   /state                   how many orders of each kind arrived
// Test fixture only.
const fs = require("fs");
const dir = process.argv[2];

function swap(file, find, put) {
  const path = `${dir}/${file}`;
  const text = fs.readFileSync(path, "utf8");
  if (text.indexOf(find) === -1) throw new Error(`simulator changed: ${file}`);
  fs.writeFileSync(path, text.replace(find, put));
}

swap("methods.js", 'valueStruct.node("Value", device[name][1])',
     'valueStruct.node("Value", /(PreSharedKey|KeyPassphrase|Password)$/.test(name) ? "" : device[name][1])');

swap("methods.js", 'eventStruct.node("EventCode", "2 PERIODIC");',
     'eventStruct.node("EventCode", device._event || "2 PERIODIC");\n  device._event = null;');

fs.appendFileSync(`${dir}/methods.js`, `
function restart(event, response) {
  return function(device, xmlIn, xmlOut, callback) {
    device._event = event;
    xmlOut.root().childNodes()[1].node(response);
    return callback(xmlOut);
  };
}
exports.Reboot = restart("1 BOOT", "cwmp:RebootResponse");
exports.FactoryReset = restart("0 BOOTSTRAP", "cwmp:FactoryResetResponse");
exports.Download = function(device, xmlIn, xmlOut, callback) {
  const name = xmlIn.get("//*[local-name()='URL']").text().split("/").pop();
  const commandKey = xmlIn.get("//*[local-name()='CommandKey']").text();
  const key = "InternetGatewayDevice.DeviceInfo.SoftwareVersion";
  const failed = device._failDownload;
  if (device[key] && !failed) device[key][1] = decodeURIComponent(name);
  if (failed) {
    device._event = "7 TRANSFER COMPLETE";
    device._transfer = commandKey;
  }
  const node = xmlOut.root().childNodes()[1].node("cwmp:DownloadResponse");
  node.node("Status", failed ? "1" : "0");
  node.node("StartTime", new Date().toISOString());
  node.node("CompleteTime", new Date().toISOString());
  return callback(xmlOut);
};
`);

fs.appendFileSync(`${dir}/methods.js`, `
const addObject = exports.AddObject;
exports.AddObject = function(device, xmlIn, xmlOut, callback) {
  if (device._addFault === "armed") device._addFault = "due";
  return addObject(device, xmlIn, xmlOut, callback);
};
["GetParameterNames", "GetParameterValues"].forEach(function(method) {
  const read = exports[method];
  exports[method] = function(device, xmlIn, xmlOut, callback) {
    if (device._addFault !== "due") return read(device, xmlIn, xmlOut, callback);
    device._addFault = null;
    const soap = xmlOut.root().childNodes()[1].node("soap-env:Fault");
    soap.node("faultcode").text("Server");
    soap.node("faultstring").text("CWMP fault");
    const fault = soap.node("detail").node("cwmp:Fault");
    fault.node("FaultCode").text("9002");
    fault.node("FaultString").text("Internal error");
    return callback(xmlOut);
  };
});
`);

// After a lost link the server may answer with plain text; end the session.
swap("simulator.js", "xml = libxmljs.parseXml(body);",
     "try { xml = libxmljs.parseXml(body); } catch (e) { xml = null; }");

// A server that goes away ends the session; a real unit tries again later.
swap("simulator.js", "return request.end(body);", `request.on("error", function() {
    inSession = false;
    device._cookie = null;
    timer = setTimeout(startSession, 1000);
  });
  return request.end(body);`);

swap("simulator.js", "function startSession() {\n", `let inSession = false;
let again = false;
let timer = null;

function startSession() {
  // A real unit asked to connect during a session connects again after it.
  if (inSession) { again = true; return; }
  inSession = true;
  clearTimeout(timer);
`);
swap("simulator.js", "httpAgent.destroy();",
     "httpAgent.destroy();\n    inSession = false;\n    if (again) { again = false; setTimeout(startSession, 50); }");
swap("simulator.js", "setTimeout(function() {\n      startSession();\n    }, 1000 * informInterval);",
     "timer = setTimeout(function() {\n      startSession();\n    }, 1000 * (+process.env.INFORM_SECONDS || informInterval));\n    if (device._event) setTimeout(startSession, 200);");
swap("simulator.js", "  methods[element.name()](device, xml, xmlOut, function(xml) {\n", `  device._counts = device._counts || {};
  device._counts[element.name()] = (device._counts[element.name()] || 0) + 1;
  if (element.name() === "FactoryReset") {
    const counts = device._counts, drop = device._drop, cookie = device._cookie;
    restore(device._factory);
    device._cookie = cookie;  // a unit answers first, then resets
    device._counts = counts;
    device._drop = drop;
  }
  methods[element.name()](device, xml, xmlOut, function(xml) {
    if (device._drop === element.name()) {
      device._drop = null;
      device._cookie = null;
      inSession = false;
      timer = setTimeout(startSession, 1500);
      return;
    }
`);

swap("simulator.js", "function handleMethod(xml) {", `function restore(text) {
  const factory = JSON.parse(text);
  for (const key of Object.keys(device)) delete device[key];
  Object.assign(device, factory);
  device._factory = text;
}

function transferComplete(next) {
  const key = device._transfer;
  if (!key) return next();
  device._transfer = null;
  const xml = createSoapDocument(1);
  const node = xml.root().childNodes()[1].node("cwmp:TransferComplete");
  node.node("CommandKey", key);
  const fault = node.node("FaultStruct");
  fault.node("FaultCode", "9010");
  fault.node("FaultString", "Download failure");
  node.node("StartTime", new Date().toISOString());
  node.node("CompleteTime", new Date().toISOString());
  sendRequest(xml, function() { next(); });
}

function handleMethod(xml) {`);

swap("simulator.js", `sendRequest(xml, function(xml) {
      sendRequest(null, function(xml) {
        handleMethod(xml);
      });
    });`, `sendRequest(xml, function(xml) {
      transferComplete(function() {
        sendRequest(null, function(xml) {
          handleMethod(xml);
        });
      });
    });`);

swap("simulator.js", "  startSession();\n}\n\n\nexports.start", `  const url = "InternetGatewayDevice.ManagementServer.ConnectionRequestURL";
  const port = +process.env.CR_PORT || 7567;
  if (device[url]) device[url][1] = "http://" + process.env.CR_HOST + ":" + port + "/";
  const factory = JSON.stringify(device);
  device._factory = factory;
  require("http").createServer(function(request, response) {
    const asked = require("url").parse(request.url, true);
    if (asked.pathname === "/state") return response.end(JSON.stringify(device._counts || {}));
    if (asked.pathname === "/control") {
      if (asked.query.drop) device._drop = asked.query.drop;
      if (asked.query.download) device._failDownload = true;
      if (asked.query.addfault) device._addFault = "armed";
      if (asked.query.mute) device._mute = asked.query.mute === "1";
      if (asked.query.reset) restore(factory);
      return response.end();
    }
    response.end();
    if (!device._mute) setTimeout(startSession, 50);
  }).listen(port);

  startSession();
}


exports.start`);
