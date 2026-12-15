package control

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"testing"
)

func packet(flag uint64, data string) []byte {
	body, _ := hex.DecodeString(data)
	b := binary.BigEndian.AppendUint64(nil, flag)
	b = binary.BigEndian.AppendUint32(b, uint32(len(body)))
	return append(b, body...)
}

func TestVideo(t *testing.T) {
	var d Decoder
	// libx264 solid-color SPS/PPS at 640x360 and 360x640.
	for i, mid := range []string{"40a02ff97011", "417051e5f011"} {
		config := packet(configFlag, "000000016764001eacd9"+mid+"000003000100000300320f162d960000000168ebe3cb22c0")
		m, f, e := d.Read(bytes.NewReader(config))
		if e != nil || m.Codec != "avc1.64001e" || m.Width != 640-280*i || m.Height != 360+280*i || m.DisplayVersion != uint64(i+1) || f[0] != 1 {
			t.Fatal(m, e)
		}
		if _, f, e = d.Read(bytes.NewReader(packet(1, "00000141ab"))); e != nil || f != nil {
			t.Fatal("delta before key")
		}
		if _, f, e = d.Read(bytes.NewReader(packet(keyFlag|25, "000000016588"))); e != nil || f[0] != 2 || binary.BigEndian.Uint64(f[1:9]) != 25 {
			t.Fatal(e)
		}
		if _, f, e = d.Read(bytes.NewReader(packet(26, "00000141ab"))); e != nil || f[0] != 3 {
			t.Fatal(e)
		}
	}
	huge := make([]byte, 12)
	binary.BigEndian.PutUint32(huge[8:], MaxFrame)
	for _, bad := range [][]byte{huge, {}, packet(1, "00000141ab")[:15], packet(keyFlag, "00000141ab"), packet(configFlag, "00000167")} {
		if _, _, err := d.Read(bytes.NewReader(bad)); err == nil {
			t.Fatal("invalid packet accepted")
		}
	}
}
