*&---------------------------------------------------------------------*
*&  Include           ZGR_REPORT_TOP
*&---------------------------------------------------------------------*

tables: mseg, mkpf, lfa1, ekko, ekpo, mara, ekbe, makt, eket, zmat_supgroup,qave,lfbw.
type-pools: slis.

data: lv_matnr type mara-matnr,
      lv_brgew type mara-brgew.

data: td_lines  type standard table of  tline.
data: wa_lines  type  tline.
data: lv_name type  thead-tdname.

types: begin of ty_mkpf,
         mblnr      type mkpf-mblnr,
         mjahr      type mkpf-mjahr,
         xblnr      type mkpf-xblnr,  "added by monika 05/09/2019
         budat      type mkpf-budat,
         bldat      type mkpf-bldat,
         bwart      type mseg-bwart,
         lgort      type mseg-lgort,
         ebeln      type mseg-ebeln,
         ebelp      type mseg-ebelp,
         lifnr      type mseg-lifnr,
         matnr      type mseg-matnr,
         menge      type mseg-menge,
         meins      type mseg-meins,
         werks      type mseg-werks,
         charg      type mseg-charg,
         ablad      type mseg-ablad,
         bukrs      type mseg-bukrs,
         lfbnr      type mseg-lfbnr,
         sgtxt      type mseg-sgtxt,
         xblnr_mkpf type mseg-xblnr_mkpf,
         labor      type t024x-labor,
         bnbtr      type mseg-bnbtr,
         zeile      type mseg-zeile,
         bsart      type ekko-bsart,  "Added on 15.05.2026
       end of ty_mkpf.

""""""""""""""""""""""""""""""""""""""""""""""""" Added By Ramamohan on 30.08.2023
types: begin of ty_vend,
         mblnr           type zsen_vend_migot-mblnr,
         zmill_name      type zsen_vend_migot-zmill_name,
         zmill_country   type zsen_vend_migot-zmill_country,
         zmill_melt_pour type zsen_vend_migot-zmill_melt_pour,
         z_compliance    type z_compliance,
       end of ty_vend.


"""""""""""""""""""""""""""""""""""""""""""""""" Added By Ramamohan on 30.08.2023

types: begin of ty_rseg,

         belnr type rseg-belnr,
         gjahr type rseg-gjahr,
         ebeln type rseg-ebeln,
         ebelp type rseg-ebelp,
         bukrs type rseg-bukrs,
         lfbnr type rseg-lfbnr,
         lfgja type lfgja, """"""""""""""""Add by sonu on 02.07.2019....
         xblnr type rseg-xblnr,
         eindt type eket-eindt,     "ADDED BY CHANDAN WRT NISHANT VERMA 27112020.....
       end of   ty_rseg.

types: begin of ty_rbkp,
         belnr type rbkp-belnr,
         gjahr type rbkp-gjahr,
         xblnr type rbkp-xblnr,
         bukrs type rbkp-bukrs,
         bldat type rbkp-bldat,
       end of   ty_rbkp.
"New Declaration for removing 102 item

types: begin of ly_mkpf,
         smbln      type mseg-smbln,   "Reference document of 101 in 102 document
         mblnr      type mkpf-mblnr,   "Matrail Document No
         budat      type mkpf-budat,   "Matrail Document Date
         bwart      type mseg-bwart,   "Movement 102,101
         ebeln      type mseg-ebeln,   "PO No
         ebelp      type mseg-ebelp,   "item line no
         matnr      type mseg-matnr,   "Mater No
         menge      type mseg-menge,   "Qty
         werks      type mseg-werks,   "Plant
         xblnr_mkpf type mseg-xblnr_mkpf,
         lfbnr      type lfbnr,
         lfpos      type lfpos,
         lfbja      type lfbja,
       end of ly_mkpf.

types: begin of ty_ekko,
         ebeln           type ekko-ebeln,
         bsart           type ekko-bsart,
         aedat           type ekko-aedat,
         waers           type ekko-waers,
         knumv           type ekko-knumv,
         bukrs           type ekko-bukrs,
         bedat           type ekko-bedat,
         lifnr           type ekko-lifnr,
         ekorg           type ekko-ekorg,
         lands           type ekko-lands,
         zzpo_logics     type ekko-zzpo_logics,
         zzcbm           type ekko-zzcbm,                  "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
         zzcbm1          type p length 10 decimals 2,                 "ADDED BY RAGHAVESH ON 13092021 WRT NISHANT VERMA
         zzgross_weight  type ekko-zzgross_weight,         "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
         zzgross_weight1 type p length 10 decimals 3,                 "ADDED BY RAGHAVESH ON 13092021 WRT NISHANT VERMA
       end of ty_ekko.

types: begin of ty_ekpo,
         ebeln type  ekpo-ebeln,
         ebelp type  ekpo-ebelp,
         txz01 type  ekpo-txz01,    "(+) bY Chandan Pradhan WRT Nishant Verma 03062021 TR:UPDK911448.
         matkl type  ekpo-matkl,
         mtart type  ekpo-mtart,
         matnr type  ekpo-matnr,
         werks type  ekpo-werks,
         menge type  ekpo-menge,
         meins type  ekpo-meins,
         netpr type  ekpo-netpr,
         netwr type  ekpo-netwr,
         peinh type  ekpo-peinh,
         mwskz type ekpo-mwskz,
         pstyp type ekpo-pstyp,
         knttp type ekpo-knttp,
       end of ty_ekpo.
"""""""""""""""""""""""""""Added by Monika 23/07/2019
types: begin of ty_ekbe1,
         ebeln type ekbe-ebeln,
         ebelp type ekbe-ebelp,
         zekkn type ekbe-zekkn,
         vgabe type ekbe-vgabe,
         gjahr type ekbe-gjahr,
         buzei type ekbe-buzei,
         belnr type ekbe-belnr,
         lfbnr type ekbe-lfbnr,
         bewtp type ekbe-bewtp,
       end of ty_ekbe1.
""""""""""""""""""""""""""""""""""End"""""""""""""""
types: begin of ty_ekbe,
         ebeln type  ekpo-ebeln,
         ebelp type  ekpo-ebelp,
         gjahr type  ekbe-gjahr,
         buzei type  ekbe-buzei, "(+) BY ABHISHEK 14.01.2023
         belnr type  ekbe-belnr,
         bwart type  mseg-bwart,
         menge type  ekpo-menge,
         dmbtr type  ekbe-dmbtr,
         lfpos type ekbe-lfpos,
         bewtp type ekbe-bewtp,
*         LFBNR TYPE  EKBE-LFBNR,

       end of ty_ekbe.

""""""""""""""""added by richard on 28/02/2025

types : begin of ty_ekbe23,
          lfbnr   type ekbe-lfbnr,
          lfpos   type ekbe-lfpos,
          bewtp   type ekbe-bewtp,
          belnr23 type ekbe-belnr,
*          belnr TYPE ekbe-belnr,
          ebeln   type ekbe-ebeln,
          ebelp   type ekbe-ebelp,
        end of ty_ekbe23.


"""""""""""""""ended on 28/02/2025

types: begin of ty_essr,
         packno type essr-packno,
         ebeln  type essr-ebeln,
         lwert  type essr-lwert,
       end of ty_essr.

types: begin of ty_esll1,
         packno     type esll-packno,
         sub_packno type esll-sub_packno,
         tbtwr      type esll-tbtwr,
         menge      type esll-menge,
       end of ty_esll1.

types: begin of ty_eslh,
         packno type eslh-packno,
         ebeln  type eslh-ebeln,
         ebelp  type eslh-ebelp,
       end of ty_eslh.

types: begin of ty_esll,
         packno     type esll-packno,
         sub_packno type esll-sub_packno,
         tbtwr      type esll-tbtwr,
         menge      type esll-menge,
       end of ty_esll.

types: begin of ty_makt,
         matnr type matnr,
         maktx type makt-maktx,
       end of ty_makt.
types: begin of ty_lfa1,
         lifnr type lfa1-lifnr,
         name1 type lfa1-name1,
       end of ty_lfa1.

types: begin of ty_eket,
         ebeln type eket-ebeln,
         ebelp type eket-ebelp,
         eindt type eket-eindt,
       end of ty_eket.


types: begin of ty_lfbw,
         lifnr     type lfbw-lifnr,
         bukrs     type lfbw-bukrs,
         witht     type lfbw-witht,
         wt_withcd type wt_withcd,
       end of ty_lfbw.

types: begin of ty_t059z,
         witht     type t059z-witht,
         wt_withcd type t059z-wt_withcd,
         qscod     type wt_owtcd,
         qsatz     type wt_qsatz,
       end of ty_t059z.

types: begin of ty_matdoc,
         ebeln type bstnr,
         mblnr type matdoc-mblnr,
         ebelp type matdoc-ebelp,
         sobkz type matdoc-sobkz,
         lfbnr type matdoc-lfbnr,
         lfpos type matdoc-lfpos,
       end of ty_matdoc.



*"""""""""""""""""""""""""""""""""""""""""""""""""""ADDED BY VISHALA""""""""""""""""""""""''
*TYPES: BEGIN OF ty_qals,
*         prueflos TYPE qals-prueflos,
*         matnr     TYPE qals-matnr ,
*         charg     TYPE qals-charg ,
*         ebeln     TYPE qals-ebeln ,
*          mjahr    TYPE qals-mjahr,
*          mblnr    TYPE qals-mblnr,
*         lmenge01 TYPE qals-lmenge01,
*       END OF ty_qals.
**
**DATA: it_qals TYPE TABLE OF ty_qals,
**      wa_qals TYPE ty_qals.
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""''


*data: it_TLINE type TABLE OF TLINE,
*      wa_TLINE type  TLINE.

types: begin of ty_final,
         sel             type c,
         mblnr           type mkpf-mblnr,
         xblnr1          type mkpf-xblnr,                       "added by monika 05/09/2019
         belnr           type ekbe-belnr,                       " ADDED BY MONIKA 23/07/2019
         ebeln           type ekpo-ebeln,
         ebelp           type ekpo-ebelp,
         matnr           type ekpo-matnr,
         maktx           type makt-maktx,
         matkl           type ekpo-matkl,
         mtart           type ekpo-mtart,
         werks           type ekpo-werks,
         lifnr           type mseg-lifnr,
         name1           type lfa1-name1,
         podat           type mkpf-budat,
         poqty           type mseg-menge,
         waers           type ekko-waers,
         netpr           type ekpo-netpr,
         netval          type p decimals 3,
         grqty           type ekbe-menge,
         grdat           type mkpf-budat,  " Posting  Date.....
         bldat           type mkpf-bldat,  " Doc. Date
         meins           type ekpo-meins,
         charg           type mseg-charg,
         aufnr           type resb-aufnr,    " by karthick R 28.07.2025
         ablad           type mseg-ablad,
         labor           type t024x-labor,
         lbtxt           type t024x-lbtxt,
         gt_weight       type mara-brgew,
         gt_weight1      type mara-brgew,
         pending         type ekpo-menge,
         cst             type kawrt,
         vat             type kawrt,
         sur             type kawrt,
         exc             type kawrt,
         ser             type kawrt,
         invdt           type rbkp-bldat,
         xblnr           type rbkp-xblnr,
         zzpo_logics     type ekko-zzpo_logics,
         text1           type string,
         bnbtr           type mseg-bnbtr,
         tot_val         type p decimals 3,
         eindt           type eket-eindt,   "ADDED BY CHANDAN WRT NISHANT VERMA 27112020
         sgtxt           type mseg-sgtxt,
         zmatsub         type mara-zmatsub, "ADDED BY CHANDAN WRT NISHANT VERMA 21-01-2021
         bsart           type ekko-bsart,   "ADDED BY RAGHAVESH TRIPATHI WRT NISHANT VERMA 10082021
*         ZZCBM           TYPE EKKO-ZZCBM,           "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
         zzcbm           type p decimals 2,           "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
*         ZZGROSS_WEIGHT  TYPE EKKO-ZZGROSS_WEIGHT,  "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
         zzgross_weight  type p decimals 3,  "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
         ntgew           type ntgew,  "ADDED BY abhishek ON 20.01.2023 UPDK913766

         zmill_name      type zsen_vend_migot-zmill_name,  "Adde by Ramamohan on 30.08.2023.
         zmill_country   type zsen_vend_migot-zmill_country, "Adde by Ramamohan on 30.08.2023
         zmill_melt_pour type zsen_vend_migot-zmill_melt_pour,
         z_compliance    type z_compliance,
         prueflos        type qave-prueflos,
         vdatum          type qave-vdatum,
         witht           type lfbw-witht,
         wt_withcd       type lfbw-wt_withcd,
         qscod           type wt_owtcd,
         lfbnr           type matdoc-lfbnr,
         lfpos           type matdoc-lfpos,
         qsatz           type wt_qsatz,
         "Adde by Ramamohan on 30.08.2023.

         belnr23         type ekbe-belnr,


         poqty_disp      type char20,
         grqty_disp      type char20,
         pending_disp    type char20,
         knttp           type ekpo-knttp,
         zeinr           type mara-zeinr,  "Added by AJITH on 30.11.2025
         """"""""""""""'ADDED BY VISHALA""""""""""""""""""""""""''
         steuc           type marc-steuc,  " HSN Code """""""""""added by vishala on 22-10-2026
*         prueflos  TYPE qals-prueflos,
         """"""""""""""""""""""""""""""""""""""""""""""""""
***************Start of changes  13.05.2026
         comp_mat        type resb-matnr,   " Component Material
         comp_desc       type makt-maktx,   " Component Description
         comp_qty        type resb-bdmng,   " Component Quantity
         comp_batch      type resb-charg,

***************End of changes   13.05.2026
       end of ty_final,

       begin of ty_t024x,
         spras type t024x-spras,
         labor type t024x-labor,
         lbtxt type t024x-lbtxt,
       end of ty_t024x,

       begin of ty_mara,
         matnr   type mara-matnr,
         matkl   type mara-matkl,
         labor   type mara-labor,
         zmatsub type mara-zmatsub, "ADDED BY CHANDAN WRT NISHANT VERMA 21-01-2021
         ntgew   type mara-ntgew, "ADDED BY ABHSIHEK 20-01-2023
         zeinr   type mara-zeinr,
       end of ty_mara,

       begin of ty_qave,
         prueflos type qave-prueflos,
         vdatum   type qave-vdatum,
       end of ty_qave.

types : begin of ty_caufv,
          aufnr type caufv-aufnr,
          objnr type caufv-objnr,
        end of ty_caufv.

types : begin of ty_jest,
          objnr type jest-objnr,
          stat  type jest-stat,
        end of ty_jest.

types : begin of ty_resb,
          charg type resb-charg,
          aufnr type resb-aufnr,
        end of ty_resb.

types : begin of ty_caufv1,
          aufnr type caufv-aufnr,
          objnr type caufv-objnr,
        end of ty_caufv1.

types : begin of ty_resb1,
          charg type resb-charg,
          aufnr type resb-aufnr,
        end of ty_resb1.

**********************Start of changes 13.05.2026
types: begin of ty_components,
         ebeln    type ekpo-ebeln,
         ebelp    type ekpo-ebelp,
         matnr    type resb-matnr,
         comp_mat type resb-matnr,
         bdmng    type resb-bdmng,
         charg    type resb-charg,
       end of ty_components.
types: begin of ty_unique_mat,
         ebeln type resb-ebeln,
         ebelp type resb-ebelp,
         matnr type resb-matnr,
       end of ty_unique_mat.
" Add these with your other DATA declarations
types: begin of gs_resb_comp,
         ebeln    type resb-ebeln,
         ebelp    type resb-ebelp,
         matnr    type resb-matnr,
         comp_mat type resb-matnr,
         bdmng    type resb-bdmng,
         charg    type resb-charg,
         maktx    type makt-maktx,
       end of gs_resb_comp.

data: gt_resb_comp type table of gs_resb_comp.
data: gs_resb_comp type gs_resb_comp.


data: gt_unique_mat type table of ty_unique_mat,
      gs_unique_mat type ty_unique_mat.
data: lt_unique_mat type table of ty_unique_mat,
      ls_unique_mat type ty_unique_mat.
***********************End of changes 13.05.2026



data : ly_caufv type table of ty_caufv,
       ls_caufv type ty_caufv,
       lt_jest  type table of ty_jest,
       wa_jest  type ty_jest,
       lt_resb  type table of ty_resb,
       wa_resb  type ty_resb,
       lt_caufv type table of ty_caufv1,
       wa_caufv type ty_caufv1,
       ly_resb  type table of   ty_resb1,
       ls_resb  type ty_resb1,
       item     type table of qals.

*DATA : lv_aufnr TYPE CHAR7.


data : kposn type char6.

""""""""""""'ADDED BY VISHALA ON 22-10-2026"""""""""""""""""""
types: begin of ty_marc,
         matnr type marc-matnr,
         werks type marc-werks,
         steuc type marc-steuc,
       end of ty_marc.

data: gt_marc type standard table of ty_marc,
      gs_marc type ty_marc.
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""'

data: it_eshl     type table of ty_eslh,
      wa_eshl     type          ty_eslh,
      it_esll     type table of ty_esll,
      wa_esll     type          ty_esll,
      it_esl      type table of ty_esll,
      wa_esl      type          ty_esll,
      it_es       type table of ty_esll,
      wa_es       type          ty_esll,
      it_es1      type table of ty_esll,
      wa_es1      type          ty_esll,
      it_essr     type table of ty_essr,
      wa_essr     type          ty_essr,
      it_eket     type table of ty_eket,
      wa_eket     type          ty_eket,
      it_lfbw     type table of ty_lfbw,
      wa_lfbw     type          ty_lfbw,
      it_t059z    type table of t059z,
      wa_t059z    type          t059z,
      """""""""""""""""""""""""""""""""""""added by richard on 28/02/2025
      it_matdoc01 type table of ty_matdoc,
      wa_matdoc01 type        ty_matdoc,
      it_ekbe23   type table of   ty_ekbe23,
      wa_ekbe23   type ty_ekbe23.
""""""""""""""""""""""""""""""""""""""""""""""""""'

data: gt_mkpf   type table of ty_mkpf,
      gt_vend   type table of ty_vend,
      gs_vend   type  ty_vend,
      gs_mkpf   type ty_mkpf,
      it_qals   type table of qals,
      wa_qals   type qals,
      it_qave   type table of ty_qave,
      wa_qave   type ty_qave,
      gy_mkpf   type table of ly_mkpf,
      ge_mkpf   type ly_mkpf,
      gt_ekko   type table of  ty_ekko,
      gs_ekko   type  ty_ekko,
      gt_ekpo   type  table of ty_ekpo,
      gs_ekpo   type ty_ekpo,
      wa_taxcom type taxcom,
      i_komv    type table of komv,
      wa_komv   type komv,
      it_konv   type table of komv,
      wa_konv   type  komv,
      gt_ekbe   type table of ty_ekbe,
      gs_ekbe   type ty_ekbe,
      it_ekbe1  type table of ty_ekbe1,  """"""""""""Monika
      wa_ekbe1  type ty_ekbe1,
      gt_makt   type table of ty_makt,
      gs_makt   type ty_makt,
      gt_lfa1   type table of ty_lfa1,
      gs_lfa1   type ty_lfa1,
      it_mara   type table of ty_mara,
      wa_mara   type ty_mara,
      it_t024x  type table of ty_t024x,
      wa_t024x  type ty_t024x,
      gt_final  type table of ty_final,
      gs_final  type ty_final,
      it_final  type table of ty_final,
      wa_final  type ty_final.


data : jsrt type kwert,
       jec3 type kwert,
       jhx3 type kwert.
data : jmop type kwert,
       jaop type kwert,
       jec1 type kwert,
       jsep type kwert.

data: it_rseg type table of ty_rseg,
      wa_rseg type          ty_rseg,
      it_rbkp type table of ty_rbkp,
      wa_rbkp type          ty_rbkp.


***-------- Data declaration for ALV Grid display ----------------- ***
data: gt_event    type table of slis_alv_event,
      gt_header   type table of slis_listheader,
      gt_fieldcat type table of slis_fieldcat_alv,
      gt_sort     type table of slis_sortinfo_alv,
      gt_head     type table of slis_listheader.


data : gs_fieldcat type slis_fieldcat_alv,
       gs_layout   type slis_layout_alv,
       gs_sort     type slis_sortinfo_alv,
       gs_event    type slis_alv_event,
       gs_head     type slis_listheader.

***----------DATA DECLERATION FOR F4 SEARCH HELP-------------------***

data:lt_return type standard table of ddshretval.

*---- ALV container objects: MOVE HERE from the main program --------*
DATA: go_dock TYPE REF TO cl_gui_docking_container,
      go_grid TYPE REF TO cl_gui_alv_grid.