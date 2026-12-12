<% import js %>\
${js.header()}

// MQTT command types (the "commandType" field), from specification/mqtt.stf. Compare
// incoming messages against these names, never against bare numbers.
% for enum in [_mqtt.get("MqttMsgType")]:
export const ${enum.name} = Object.freeze({
   % for const in enum.consts:
    ${const.aligned_name} : ${const.aligned_hex_value},
    % endfor
});
% endfor
