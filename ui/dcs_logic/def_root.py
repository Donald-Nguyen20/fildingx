# -*- coding: utf-8 -*-
"""Tim thu muc du lieu goc cua hang (DEF) - dung chung cho macro_def va block_params.

Vi sao tach rieng: hai module do truoc day moi ben tu tinh duong dan mot kieu giong
nhau, nen sua mot ben la lech ngay. Cac ham khac lai bam theo ket qua cua chung
(block_sources.vendor_root() lui 2 cap tu SR21E ra de tim DEF\\MCR\\MacroDef.db),
nen duong dan phai la MOT nguon duy nhat.

Ba cho duoc tim, theo dung thu tu nay:

  <goc>\\DEF\\SR21E              chay tu ma nguon -> C:\\T_Designer\\DEF, va la cho
                                 ban dong goi doc DEF chep ra CANH .exe
  <canh goi core>\\DEF\\SR21E    DEF GOI SAN trong ban dong goi (_internal\\DEF)
  <goc>\\T_Designer\\DEF\\SR21E  du phong khi app nam ngay canh thu muc cai dat

Ban canh .exe duoc xet TRUOC ban goi san: goi san la ban di kem luc phat hanh, con
ban canh .exe la ban nguoi dung co y dat de de len (vd hang cap DEF moi hon) - de
nguoc lai thi khong con cach nao thay the ma khong phai dong goi lai.
"""
from __future__ import annotations
import os


def cac_goc_def(file_module, root=None):
    """Cac thu muc DEF\\SR21E ung vien, theo thu tu uu tien.

    file_module: __file__ cua module goi (nam trong goi core/).
    root: chi dinh thang thu muc goc, bo qua moi suy luan - dung cho kiem thu va cho
          cho nao da biet truoc T-Designer nam o dau.
    """
    if root is not None:
        return [os.path.join(root, "DEF", "SR21E"),
                os.path.join(root, "T_Designer", "DEF", "SR21E")]
    core = os.path.dirname(os.path.abspath(file_module))
    canh_goi = os.path.dirname(core)      # _internal khi da dong goi
    goc = os.path.dirname(canh_goi)       # thu muc chua .exe, hoac C:\T_Designer khi dev
    return [os.path.join(goc, "DEF", "SR21E"),
            os.path.join(canh_goi, "DEF", "SR21E"),
            os.path.join(goc, "T_Designer", "DEF", "SR21E")]
