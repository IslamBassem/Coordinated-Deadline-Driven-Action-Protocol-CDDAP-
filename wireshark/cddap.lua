-- CDDAP v1.0 dissector. Use: wireshark -X lua_script:wireshark/cddap.lua file.pcap
local p = Proto("cddap", "Coordinated Deadline-Driven Action Protocol")
local types = {[1]="SYNC_REQ", [2]="SYNC_RESP", [3]="EXECUTE_AT", [4]="ACTION_CONFIRM"}
local f = {
  magic = ProtoField.uint8("cddap.magic", "Protocol_ID", base.HEX),
  ver   = ProtoField.uint8("cddap.version", "Version"),
  mtype = ProtoField.uint8("cddap.type", "Msg_Type", base.HEX, types),
  flags = ProtoField.uint8("cddap.flags", "Flags", base.HEX),
  urg   = ProtoField.bool("cddap.flags.urg", "URG", 8, nil, 0x80),
  drp   = ProtoField.bool("cddap.flags.drp", "DRP", 8, nil, 0x40),
  lck   = ProtoField.bool("cddap.flags.lck", "LCK", 8, nil, 0x20),
  cid   = ProtoField.uint8("cddap.client_id", "Client_ID", base.DEC, nil, 0x1F),
  seq   = ProtoField.uint32("cddap.seq", "Sequence_Number"),
  ts1   = ProtoField.uint64("cddap.ts1", "Timestamp_1 (us)"),
  ts2   = ProtoField.uint64("cddap.ts2", "Timestamp_2 (us)"),
  aux   = ProtoField.uint32("cddap.aux", "Aux_Field"),
  texec = ProtoField.uint64("cddap.t_true_exec", "t_true_exec (us)"),
  theta = ProtoField.int64("cddap.theta_bar", "theta_bar (us)"),
}
p.fields = f

function p.dissector(buf, pinfo, tree)
  if buf:len() < 28 or buf(0,1):uint() ~= 0xCD then return 0 end
  pinfo.cols.protocol = "CDDAP"
  local t = tree:add(p, buf())
  t:add(f.magic, buf(0,1)); t:add(f.ver, buf(1,1)); t:add(f.mtype, buf(2,1))
  local fl = t:add(f.flags, buf(3,1))
  fl:add(f.urg, buf(3,1)); fl:add(f.drp, buf(3,1)); fl:add(f.lck, buf(3,1)); fl:add(f.cid, buf(3,1))
  t:add(f.seq, buf(4,4)); t:add(f.ts1, buf(8,8)); t:add(f.ts2, buf(16,8)); t:add(f.aux, buf(24,4))
  local mtype = buf(2,1):uint()
  if mtype == 4 and buf:len() >= 44 then t:add(f.texec, buf(28,8)); t:add(f.theta, buf(36,8)) end
  pinfo.cols.info = string.format("%s client=%d seq=%d", types[mtype] or "?",
                                  bit32.band(buf(3,1):uint(), 0x1F), buf(4,4):uint())
  return buf:len()
end

local udp = DissectorTable.get("udp.port")
udp:add(9000, p)
udp:add(9100, p)   -- userspace relay front port
