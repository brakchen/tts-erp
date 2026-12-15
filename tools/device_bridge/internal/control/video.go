package control

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"

	"github.com/bluenviron/mediacommon/v2/pkg/codecs/h264"
)

const (
	Version           = "3.3.3"
	SHA256            = "7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0"
	MaxFrame          = 4 << 20
	configFlag uint64 = 1 << 63
	keyFlag    uint64 = 1 << 62
)

var errFrame = errors.New("INVALID_VIDEO_FRAME")

type Meta struct {
	Type           string `json:"type"`
	Codec          string `json:"codec"`
	Width          int    `json:"width"`
	Height         int    `json:"height"`
	Rotation       int    `json:"rotation"`
	DisplayVersion uint64 `json:"displayVersion"`
}
type Decoder struct {
	meta    Meta
	waiting bool
}

func (d *Decoder) Read(r io.Reader) (*Meta, []byte, error) {
	var header [12]byte
	if _, e := io.ReadFull(r, header[:]); e != nil {
		return nil, nil, e
	}
	flags := binary.BigEndian.Uint64(header[:])
	n := binary.BigEndian.Uint32(header[8:])
	if n < 4 || n > MaxFrame-9 || flags&configFlag != 0 && flags != configFlag {
		return nil, nil, errFrame
	}
	b := make([]byte, 9+int(n))
	if _, e := io.ReadFull(r, b[9:]); e != nil {
		return nil, nil, e
	}
	var units h264.AnnexB
	if units.Unmarshal(b[9:]) != nil {
		return nil, nil, errFrame
	}
	var sps []byte
	var pps, idr, delta bool
	for _, nal := range units {
		if len(nal) < 1 || nal[0]&128 != 0 {
			return nil, nil, errFrame
		}
		switch nal[0] & 31 {
		case 7:
			sps = nal
		case 8:
			pps = true
		case 5:
			idr = true
		case 1:
			delta = true
		}
	}
	if flags == configFlag {
		var p h264.SPS
		if len(sps) < 4 || !pps || idr || delta || p.Unmarshal(sps) != nil {
			return nil, nil, errFrame
		}
		w, h := p.Width(), p.Height()
		if w <= 0 || h <= 0 || w > 1024 || h > 1024 {
			return nil, nil, errFrame
		}
		// scrcpy encodes upright pixels. A new SPS invalidates prior touch coordinates.
		d.meta = Meta{Type: "meta", Codec: fmt.Sprintf("avc1.%x", sps[1:4]), Width: w, Height: h, DisplayVersion: d.meta.DisplayVersion + 1}
		d.waiting = true
		b[0] = 1
		meta := d.meta
		return &meta, b, nil
	}
	if d.meta.DisplayVersion == 0 || idr == delta || idr != (flags&keyFlag != 0) || sps != nil || pps {
		return nil, nil, errFrame
	}
	if idr {
		d.waiting = false
		b[0] = 2
	} else if d.waiting {
		return nil, nil, nil
	} else {
		b[0] = 3
	}
	binary.BigEndian.PutUint64(b[1:9], flags&^keyFlag)
	return nil, b, nil
}
