*&---------------------------------------------------------------------*
*&  Include           ZGR_REPORT_FORM
*&---------------------------------------------------------------------*
*&---------------------------------------------------------------------*
*&      Form  VALIDATION
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form validation .

endform.                    " VALIDATION
*&---------------------------------------------------------------------*
*&      Form  GET_DATA
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form get_data .
*  break zslabap2.

  if s_budat[] is not initial.
    select  a~mblnr
            a~mjahr
            a~xblnr  "added by monika
            a~budat  " Posting Date....
            a~bldat  " Doc. Date...
            b~bwart
            b~lgort
            b~ebeln
            b~ebelp
            b~lifnr
            b~matnr
            b~menge
            b~meins
            b~werks
            b~waers
            b~charg
            b~ablad
            b~bukrs
            b~lfbnr
            b~xblnr_mkpf
            b~bnbtr
            b~sgtxt
            b~zeile
            into corresponding fields of table gt_mkpf
            from mkpf as a
            inner join mseg as b on a~mblnr = b~mblnr
                                and a~mjahr = b~mjahr
            where  a~budat in s_budat      " Doc. Date  to pd   according to somuni sir
              and  b~bwart in ('101','105','905')
              and  b~lifnr in s_lifnr
              and  b~werks in s_werks
              and  b~ebeln in s_ebeln
              and  b~matnr in s_matnr
              and  b~charg in s_charg.              " Added By Ramamohan on 30.08.2023

    delete gt_mkpf where ebeln is initial.

    SORT gt_mkpf by mblnr ASCENDING EBELP ASCENDING  .  "Added on 15.05.2026
*DELETE ADJACENT DUPLICATES FROM gt_mkpf COMPARING mblnr EBELP. "Added on 15.05.2026

    """"""""""""""""""""""""""""""""""""""""""""""""""""" " Added By Ramamohan on 30.08.2023


    if gt_mkpf is not initial.
      select mblnr
             zmill_name
             zmill_country
             zmill_melt_pour
             z_compliance
             from zsen_vend_migot
             into table gt_vend
             for all entries in gt_mkpf
             where mblnr = gt_mkpf-mblnr.

      if sy-subrc = 0.
        sort gt_vend by mblnr.
      endif.
    endif.

    """"""""ADDED BY VISHALA ON 25-03-2025""""""""""""""""
    if gt_mkpf is not initial.
      refresh it_matdoc01.
      select ebeln
             mblnr
             ebelp
             sobkz
             lfbnr
             lfpos
        from matdoc
        into table it_matdoc01
        for all entries in gt_mkpf
        where mblnr = gt_mkpf-mblnr
        and   ebeln = gt_mkpf-ebeln
        and   ebelp = gt_mkpf-ebelp
        and   ( sobkz is null or sobkz = '' ).

      if it_matdoc01 is not initial.
        refresh it_ekbe23.
        select lfbnr
               lfpos
               bewtp
               belnr
               ebeln
               ebelp
          from ekbe
          into table it_ekbe23
          for all entries in it_matdoc01
          where lfbnr = it_matdoc01-lfbnr
            and lfpos = it_matdoc01-lfpos
            and bewtp = 'Q'.
      endif.
    endif.
  endif.


  """"""""""""""""ended """"""""""""""""""""""""""""""""""""""'
  """""""""""""""""""""""""""""""""""""""""""""""""""""" " Added By Ramamohan on 30.08.2023

  select b~smbln
         a~mblnr
         a~budat  " Posting Date....
         a~bldat  " Doc. Date...
         b~bwart
         b~ebeln
         b~ebelp
         b~matnr
         b~menge
         b~werks
         b~xblnr_mkpf
         b~lfbnr
         b~lfpos
         b~lfbja
         into corresponding fields of table gy_mkpf
         from mkpf as a
         inner join mseg as b on a~mblnr = b~mblnr
                             and a~mjahr = b~mjahr
*           WHERE a~budat IN s_budat     " Doc. Date
*             AND  b~bwart in ('102','122')
*             AND  b~lifnr IN s_lifnr
*             AND  b~werks IN s_werks
*             AND  b~ebeln IN s_ebeln
*             AND  b~matnr IN s_matnr.
*           WHERE a~budat IN s_budat     " Doc. Date
          where  b~bwart in ('102','122','106', '906' )
           and  b~lifnr in s_lifnr
           and  b~werks in s_werks
           and  b~ebeln in s_ebeln
           and  b~matnr in s_matnr.

  """""""""""""""""""""""
  loop at gy_mkpf into ge_mkpf where bwart eq '122'.
    if ge_mkpf-xblnr_mkpf is not initial.
      delete gt_mkpf where xblnr_mkpf = ge_mkpf-xblnr_mkpf.
    else.
      delete gt_mkpf where mblnr = ge_mkpf-lfbnr and mjahr = ge_mkpf-lfbja.
    endif.
    clear: ge_mkpf.
  endloop.
  """"""""""""""""""""""""

  if gt_mkpf[] is not initial.

*      SELECT belnr
*             gjahr
*             ebeln
*             ebelp
*             bukrs
*             lfbnr
*             xblnr
*             FROM rseg INTO CORRESPONDING FIELDS OF TABLE it_rseg
*             FOR ALL ENTRIES IN gt_mkpf
*             WHERE bukrs EQ gt_mkpf-bukrs
*             AND   gjahr EQ gt_mkpf-mjahr
*             AND   ebeln EQ gt_mkpf-ebeln
*             AND   ebelp EQ gt_mkpf-ebelp
*             AND   werks EQ gt_mkpf-werks.

    """"""""""""""""""""""""""""""""""""""""""""""""""""""""""Add by sonu on 02.07.2019....

    select belnr
           gjahr
           ebeln
           ebelp
           bukrs
           lfbnr
           lfgja
           xblnr

           from rseg into corresponding fields of table it_rseg
           for all entries in gt_mkpf
           where lfbnr eq gt_mkpf-mblnr
           and   ebeln eq gt_mkpf-ebeln    " Monika
           and   xblnr eq gt_mkpf-xblnr_mkpf  "Monika
           and   lfgja eq gt_mkpf-mjahr
           and   bukrs eq gt_mkpf-bukrs.

    """"""""""""""""""""""""""Code added by Monika
    if gt_mkpf is not initial.

      select  ebeln
              ebelp
              zekkn
              vgabe
              gjahr
              belnr
              buzei
              bewtp lfbnr from ekbe
                               into corresponding fields of table it_ekbe1
               for all entries in gt_mkpf
               where  bewtp in ('T','Q')
                 and lfbnr eq gt_mkpf-mblnr
                 and ebeln eq gt_mkpf-ebeln
                and   werks in s_werks.
    endif.
  endif.
  select  ebeln
       bsart
       aedat
       waers
       knumv
       bukrs
       bedat
       lifnr
       ekorg
       lands
      zzpo_logics
      zzcbm
      zzgross_weight
      from ekko
      into corresponding fields of table gt_ekko
      for all entries in gt_mkpf
      where ebeln eq gt_mkpf-ebeln
*        AND   BSART NE 'AN'.
       and bsart in s_bsart.  "ADDED BY RAGHAVESH WRT NISHANT VERMA 10082021
*""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""'
*  SELECT * FROM qals
* INTO TABLE it_qals
* FOR ALL ENTRIES IN gt_mkpf
* WHERE mblnr EQ gt_mkpf-mblnr.

  if gt_mkpf is not initial.

    select prueflos
           matnr
           charg
           ebeln
           mblnr
           mjahr
           lmenge01
           stat14
      from qals
      into corresponding fields of table it_qals
      for all entries in gt_mkpf
     where matnr = gt_mkpf-matnr
  and   charg = gt_mkpf-charg
  and   ebeln = gt_mkpf-ebeln
  and   mblnr = gt_mkpf-mblnr
  and   mjahr = gt_mkpf-mjahr.
*AND STAT14 = 'X'.

    sort it_qals by matnr charg ebeln mblnr mjahr.

  endif.


  """""""""""""""""""""""""""""""""""""""""""""""""""""""""" Added by Ramamohan on 01.09.2023.
  "*************Changes added on 28/07/2025 ny karthick R.
  item[] = it_qals[].

  delete item[] where charg is initial.

  select charg
         aufnr
     from resb
     into table lt_resb
     for all entries in item
     where charg eq item-charg              "@it_qals-charg
     and charg ne ' '
     and aufnr ne ' '.

  sort  lt_resb by charg ascending aufnr descending.
  delete adjacent duplicates from lt_resb comparing charg .

  if lt_resb is not initial.

    select aufnr
           objnr
      from caufv
      into table lt_caufv
      for all entries in lt_resb
      where aufnr = lt_resb-aufnr.

  endif.

  if lt_caufv is not initial.

    select objnr
           stat
       from jest
       into table lt_jest
       for all entries in lt_caufv
       where objnr = lt_caufv-objnr
       and   stat ne 'I0045'.

  endif.

  delete adjacent duplicates from lt_jest comparing objnr .

  if lt_jest is not initial.

    select aufnr
           objnr
      from caufv
      into table ly_caufv      "@DATA(ly_caufv)
      for all entries in lt_jest
      where  objnr = lt_jest-objnr.

  endif.

  if ly_caufv is not initial.

    select charg
           aufnr
      from resb
     into table ly_resb
     for all entries in ly_caufv
     where aufnr = ly_caufv-aufnr.


  endif.

  "*************Changes ended on 28/07/2025 ny karthick R.



  if it_qals is not initial.
    select prueflos
           vdatum
           from qave
           into table it_qave
           for all entries in it_qals
           where prueflos eq it_qals-prueflos.
    if sy-subrc = 0.
      sort it_qave by prueflos.
    endif.
  endif.


  """""""""""""""""""""""""""""""""""""""""""""""""""""""""" Added by Ramamohan on 01.09.2023.

  select lifnr
         name1
  from lfa1
  into corresponding fields of table gt_lfa1
  for all entries in gt_mkpf
  where lifnr eq gt_mkpf-lifnr.

  if it_rseg is not initial.

    select belnr
           gjahr
           xblnr
           bukrs
           bldat
           from rbkp into corresponding fields of table it_rbkp
           for all entries in it_rseg
           where belnr eq it_rseg-belnr
*               and   bldat eq it_rseg-gjahr "Monika
           and   xblnr eq it_rseg-xblnr     "Monika
           and   gjahr eq it_rseg-gjahr
           and   bukrs eq it_rseg-bukrs.

  endif.




  if gt_ekko is not initial.

    select packno
           ebeln
           lwert
           from essr into corresponding fields of table it_essr
           for all entries in gt_ekko
           where ebeln = gt_ekko-ebeln.


    select ebeln
           eindt  from eket into corresponding fields of table it_eket
           for all entries in gt_ekko
           where ebeln = gt_ekko-ebeln.



    select ebeln
           ebelp
           packno from eslh
    into corresponding fields of table it_eshl
    for all entries in gt_ekko
    where   ebeln = gt_ekko-ebeln.


    select lifnr
           bukrs
           witht
           wt_withcd from lfbw  into corresponding fields of table it_lfbw
          for all entries in gt_ekko where bukrs = gt_ekko-bukrs
                                       and lifnr = gt_ekko-lifnr.

    if not it_lfbw is initial.

      select * from t059z into corresponding fields of table it_t059z
            for all entries in it_lfbw where witht = it_lfbw-witht
                                       and   wt_withcd = it_lfbw-wt_withcd.
*
*               IF NOT IT_T059Z is INITIAL.
*
*                 SELECT MBLNR
*                        EBELN
*                        EBELP
*                        LFBNR
*                        LFPOS
*                        SOBKZ FROM MATDOC INTO CORRESPONDING FIELDS OF IT_MATDOC
*                        FOR ALL ENTRIES IN GT_MKPF WHERE SOBKZ = 'SPACE'
*                                                      AND MBLNR = Gt_mkpf-MBLNR.




      if not it_essr is initial.
        select packno
               sub_packno
               tbtwr
               menge
               from esll into corresponding fields of table it_es
               for all entries in it_essr
               where packno = it_essr-packno.

      endif.
      if not it_es is initial.
        select packno
               sub_packno
               tbtwr
               menge
               from esll into corresponding fields of table it_es1
               for all entries in it_es
               where packno = it_es-sub_packno.
      endif.


      if it_eshl is not initial.
        select packno sub_packno tbtwr
        from esll
        into corresponding fields of table it_esll
        for all entries in it_eshl
        where packno = it_eshl-packno.
      endif.


      if it_esll is not initial.
        select packno sub_packno tbtwr menge
        from esll
        into corresponding fields of table it_esl
        for all entries in it_esll
        where packno = it_esll-sub_packno.
      endif.

    endif.



    if gt_ekko[] is not initial.
      select  ebeln
             ebelp
             matkl
             mtart
             matnr
             werks
             menge
             meins
             netpr
             netwr
             peinh
             mwskz
             pstyp
             txz01
             knttp
                       "(+) bY Chandan Pradhan WRT Nishant Verma 03062021 TR:UPDK911448.
       from ekpo
       into corresponding fields of table gt_ekpo
       for all entries in gt_ekko
       where ebeln eq gt_ekko-ebeln
*              AND loekz NE 'L'
              and matkl in s_matkl
              and mtart in s_mtart.
    endif.
    if gt_ekpo[] is not initial.
      select matnr
             maktx
      into corresponding fields of table gt_makt
      from makt
      for all entries in gt_ekpo
      where matnr eq gt_ekpo-matnr
              and  spras = 'EN'.

      """""""""""""""""" HSN Code (Control Code) from plant data - MARC-STEUC
      select matnr
             werks
             steuc
        from marc
        into table gt_marc
        for all entries in gt_ekpo
        where matnr = gt_ekpo-matnr
          and werks = gt_ekpo-werks.
      if sy-subrc = 0.
        sort gt_marc by matnr werks.
      endif.
      """""""""""""""""" End of HSN Code select

      select ebeln
             ebelp
             gjahr
             buzei
             belnr
             bwart
             menge
             dmbtr
             lfbnr
      from ekbe
      into corresponding fields of table gt_ekbe
      for all entries in gt_ekpo
        where ebeln eq gt_ekpo-ebeln
              and  ebelp eq gt_ekpo-ebelp
              and  bwart in ('101','105' ,'905')
              and  budat in s_budat.

      select  matnr
        matkl
        labor
        zmatsub       ""ADDED BY CHANDAN WRT NISHANT VERMA 21-01-2021
        ntgew       ""ADDED BY ABHISHEK 20-01-2023
        zeinr
  from mara
  into table it_mara
  for all entries in gt_ekpo
  where matnr  =  gt_ekpo-matnr
        and zmatsub = s_matsub.

      if sy-subrc  = 0.
        sort it_mara by matnr.
      endif.

      if not it_mara is initial.
        select  spras
                labor
                lbtxt
         from t024x
         into table it_t024x
         for all entries in it_mara
         where  spras = sy-langu    and
                labor = it_mara-labor.


        if sy-subrc = 0.
          sort  it_t024x by spras labor.
        endif.
      endif.


    endif.
  else.
    message 'No data Found'  type 'S'.
    leave to transaction sy-tcode.
  endif.
*  ENDIF.



*  " changes done by karthick on 15.05.2026

  select ebeln,
         ebelp,
         matnr ,
         baugr ,
         bdmng,
         charg
    into  table @gt_resb_comp
    from resb
    for all entries in @gt_mkpf
    where ebeln = @gt_mkpf-ebeln
      and ebelp = @gt_mkpf-ebelp
      and baugr = @gt_mkpf-matnr.


*  " changes done by karthick on 15.05.2026



endform.                    " GET_DATA
*&---------------------------------------------------------------------*
*&      Form  PROCESS_DATA
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form process_data .

  loop at gt_mkpf into gs_mkpf.
*------------------------------------------
    clear lv_name.
    lv_name = gs_mkpf-ebeln.
    refresh td_lines.
    call function 'READ_TEXT'
      exporting
*       CLIENT                  = SY-MANDT
        id                      = 'F21'
        language                = sy-langu
        name                    = lv_name
        object                  = 'EKKO'
      tables
        lines                   = td_lines
      exceptions
        id                      = 1
        language                = 2
        name                    = 3
        not_found               = 4
        object                  = 5
        reference_check         = 6
        wrong_access_to_archive = 7
        others                  = 8.


    loop at td_lines into wa_lines.
      concatenate gs_final-text1  wa_lines-tdline into  gs_final-text1.
      clear wa_lines.
    endloop.


*-----------------------------------------


    clear: wa_rseg,wa_eket.
    """""""""""Add by sonu on 02.07.2019....
*    READ TABLE it_rseg INTO wa_rseg WITH KEY bukrs = gs_mkpf-bukrs gjahr = gs_mkpf-mjahr ebeln = gs_mkpf-ebeln ebelp = gs_mkpf-ebelp.
    read table it_rseg into wa_rseg with key bukrs = gs_mkpf-bukrs lfbnr = gs_mkpf-mblnr lfgja = gs_mkpf-mjahr.
    if sy-subrc eq 0.
      gs_final-eindt  = wa_eket-eindt.
      clear wa_rbkp.
      read table it_rbkp into wa_rbkp with key belnr = wa_rseg-belnr bukrs = wa_rseg-bukrs gjahr = wa_rseg-gjahr.
      if sy-subrc eq 0.

        gs_final-invdt = wa_rbkp-bldat.
        gs_final-xblnr = wa_rbkp-xblnr.

      endif.

    endif.

    read table gy_mkpf into ge_mkpf with key smbln = gs_mkpf-mblnr
                                             ebelp = gs_mkpf-ebelp
                                             matnr = gs_mkpf-matnr.
    if sy-subrc <> 0.
      read table gt_ekpo into gs_ekpo with key ebeln = gs_mkpf-ebeln
                                                ebelp = gs_mkpf-ebelp
                                                matnr = gs_mkpf-matnr.
      if sy-subrc = 0.
        gs_final-mblnr = gs_mkpf-mblnr.      " mat. doc. no....
        gs_final-labor = gs_mkpf-labor.      " Operation
        gs_final-ebeln = gs_ekpo-ebeln.      " PO no
        gs_final-ebelp = gs_ekpo-ebelp.      " item
        gs_final-matnr = gs_ekpo-matnr.      " material
        gs_final-charg = gs_mkpf-charg.   "Barch/MRN
        gs_final-ablad = gs_mkpf-ablad.   "Heat No
        gs_final-xblnr1 = gs_mkpf-xblnr.   "Migo invoice no.   " added by monika
        gs_final-bnbtr = gs_mkpf-bnbtr.   "Migo invoice no.   " added by monika
        gs_final-sgtxt  = gs_mkpf-sgtxt.
        gs_final-knttp = gs_ekpo-knttp. " TEXT Added by Raghavesh on 04122020 wrt Nishant Verma



        """""""""""""""""'added by richard on 28/02/2025""""""""""'
        read table it_matdoc01 into wa_matdoc01 with key mblnr = gs_mkpf-mblnr
                                                         ebeln = gs_mkpf-ebeln
                                                           ebelp = gs_mkpf-ebelp
                                                           sobkz  = ''.
        if sy-subrc = 0.

          read table it_ekbe23 into wa_ekbe23 with key  ebeln = wa_matdoc01-ebeln
                                                         ebelp = wa_matdoc01-ebelp
                                                         lfbnr = wa_matdoc01-lfbnr
                                                        lfpos = wa_matdoc01-lfpos
                                                        bewtp = 'Q'.
          if sy-subrc = 0.
            gs_final-belnr23 = wa_ekbe23-belnr23.

          endif.
        endif.

        if wa_ekbe23-lfbnr is initial.  """""''ADDED BY VISHALA ON 03/04/2025
          clear gs_final-belnr23.
        endif.
        """""""""""""ended y richardb
        read table gt_makt into gs_makt with key matnr = gs_ekpo-matnr.
        if sy-subrc = 0.
          gs_final-maktx = gs_ekpo-txz01.   "(+) bY Chandan Pradhan WRT Nishant Verma 03062021 TR:UPDK911448.
        endif.
        gs_final-matkl = gs_ekpo-matkl.
        gs_final-mtart = gs_ekpo-mtart.
        gs_final-werks = gs_ekpo-werks.
        gs_final-lifnr = gs_mkpf-lifnr.

        """""""""""""""""" HSN Code for material / plant combination of this row
        read table gt_marc into gs_marc
             with key matnr = gs_ekpo-matnr
                      werks = gs_ekpo-werks
             binary search.
        if sy-subrc = 0.
          gs_final-steuc = gs_marc-steuc.
        endif.
        """""""""""""""""" End of HSN Code

*        READ TABLE it_qals INTO wa_qals WITH KEY mblnr = gs_mkpf-mblnr charg = gs_final-charg."CHARG ADDED BY ABHISHEK 14.12.2022 UPDK913679
*        IF sy-subrc EQ 0.
*          gs_final-pending =  gs_mkpf-menge - wa_qals-lmenge01.
*        ENDIF.

        read table it_qals into wa_qals
          with key matnr = gs_mkpf-matnr
                   charg = gs_mkpf-charg
                   ebeln = gs_mkpf-ebeln
                   mblnr = gs_mkpf-mblnr
                   mjahr = gs_mkpf-mjahr
*          STAT14 = 'X'
          binary search.

        if sy-subrc = 0.

          "Inspection Lot
          gs_final-prueflos = wa_qals-prueflos.

          "Quality Pending
          gs_final-pending = gs_mkpf-menge - wa_qals-lmenge01.

        endif.
        """""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""" Added By Ramamohan 01.09.2023.

        """""""""""""""""""""""""""added by karthick 28.07.2025.

        read table ly_resb into data(ls_resb) with key  charg = gs_final-charg." objnr = wa_jest-objnr.
        if sy-subrc eq 0.

          call function 'CONVERSION_EXIT_ALPHA_OUTPUT'
            exporting
              input  = ls_resb-aufnr
            importing
              output = ls_resb-aufnr.


          gs_final-aufnr = ls_resb-aufnr.  "ls_resb-aufnr.

        endif.

        """""""""""""""""""""""""""ended by karthick 28.07.2025.

        read table it_qave into wa_qave with key prueflos = wa_qals-prueflos. ".CHARG = GS_FINAL-CHARG."CHARG ADDED BY ABHISHEK 14.12.2022 UPDK913679
        if sy-subrc eq 0.
          gs_final-vdatum =  wa_qave-vdatum.
        endif.

        """""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""" Added By Ramamohan 01.09.2023.

        read table gt_lfa1 into gs_lfa1 with key lifnr = gs_mkpf-lifnr.
        if sy-subrc = 0.
          gs_final-name1 = gs_lfa1-name1.
        endif.



        clear kposn.
        concatenate '0' gs_mkpf-ebelp into kposn.

        read table gt_ekko into gs_ekko with key ebeln = gs_mkpf-ebeln.
        if sy-subrc = 0.
          gs_final-podat = gs_ekko-aedat.      " PO date....
          gs_final-waers = gs_ekko-waers.
          gs_final-bsart = gs_ekko-bsart. "ADDED BY RAGHAVESH WRT NISHANT VERMA 10082021
          wa_taxcom-bukrs = gs_ekko-bukrs.
          wa_taxcom-budat = gs_ekko-bedat.
          wa_taxcom-bldat = gs_ekko-bedat.
          wa_taxcom-waers = gs_ekko-waers.
          wa_taxcom-hwaer = gs_ekko-waers.
          wa_taxcom-lifnr = gs_ekko-lifnr.
          wa_taxcom-ekorg = gs_ekko-ekorg.
          wa_taxcom-land1 = gs_ekko-lands.
          gs_final-zzpo_logics  = gs_ekko-zzpo_logics.
          gs_ekko-zzcbm1           = gs_ekko-zzcbm.
          gs_ekko-zzgross_weight1  = gs_ekko-zzgross_weight.
*          GS_FINAL-ZZCBM           = GS_EKKO-ZZCBM.                 "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
          gs_final-zzcbm           = gs_ekko-zzcbm1.                 "ADDED BY RAGHAVESH ON 13092021 WRT NISHANT VERMA
*          GS_FINAL-ZZGROSS_WEIGHT  = GS_EKKO-ZZGROSS_WEIGHT.        "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
          gs_final-zzgross_weight  = gs_ekko-zzgross_weight1.        "ADDED BY RAGHAVESH ON 13092021 WRT NISHANT VERMA

        endif.

        wa_taxcom-kposn = gs_ekpo-ebelp.
        wa_taxcom-mwskz = gs_ekpo-mwskz.
        wa_taxcom-wrbtr = gs_ekpo-netwr.
        wa_taxcom-xmwst = 'X'.
        wa_taxcom-matnr = gs_ekpo-matnr.
        wa_taxcom-werks = gs_ekpo-werks.
        wa_taxcom-matkl = gs_ekpo-matkl.
        wa_taxcom-meins = gs_ekpo-meins.
        wa_taxcom-mglme = gs_ekpo-menge.
        wa_taxcom-mtart = gs_ekpo-mtart.
        wa_taxcom-ebeln = gs_ekpo-ebeln.
        wa_taxcom-ebelp = gs_ekpo-ebelp.
        clear i_komv.


        call function 'CALCULATE_TAX_ITEM'
          exporting
            i_taxcom            = wa_taxcom
          importing
            e_taxcom            = wa_taxcom
          tables
            t_xkomv             = i_komv
          exceptions
            mwskz_not_defined   = 1
            mwskz_not_found     = 2
            mwskz_not_valid     = 3
            steuerbetrag_falsch = 4
            country_not_found   = 5
            others              = 6.
        if sy-subrc <> 0.
        endif.

        clear wa_taxcom.

        gs_final-poqty = gs_ekpo-menge.      " PO Qauntity
        gs_final-meins = gs_ekpo-meins.      " UNIT.
        gs_final-grdat = gs_mkpf-budat.      " Posting Date......
        gs_final-bldat = gs_mkpf-bldat.      " Document Date
        """""""""ADDED BY MONIKA 23/07/2019
*Delete ADJACENT DUPLICATES FROM menge COMPARING ebeln ebelp mblnr.
        """""""""""""""""""""""""""""""""""""""""""""""""" Added By Ramamohan on 30.08.2023.

        read table gt_vend into gs_vend with key mblnr = gs_mkpf-mblnr.
        if sy-subrc = 0.
          gs_final-zmill_name = gs_vend-zmill_name.
          gs_final-zmill_country = gs_vend-zmill_country.
          gs_final-zmill_melt_pour = gs_vend-zmill_melt_pour.
          gs_final-z_compliance = gs_vend-z_compliance.
        endif.
        """"""""""""""""""""""""""""""""""""""""""""""""  Added By Ramamohan on 30.08.2023.


        read table it_ekbe1 into wa_ekbe1 with key lfbnr = gs_mkpf-mblnr .
        if sy-subrc = 0.
          gs_final-belnr23 = wa_ekbe1-belnr.
        endif.

        read table it_eket  into wa_eket  with key ebeln = gs_mkpf-ebeln.
        if sy-subrc = 0.
          gs_final-eindt  = wa_eket-eindt.
        endif.
        """"""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""

        read table it_lfbw into wa_lfbw with key bukrs = gs_ekko-bukrs
                                                 lifnr = gs_ekko-lifnr.
        if sy-subrc = 0.

          gs_final-witht = wa_lfbw-witht.
          gs_final-wt_withcd = wa_lfbw-wt_withcd.



        endif.

*          READ TABLE IT_MATDOC into WA_MATDOC WITH KEY
*                                                       MBLNR = GS_FINAL-belnr
*                                                       EBELN = GS_FINAL-EBELN
*                                                       EBELP = GS_FINAL-EBELP.
*          IF SY-SUBRC EQ 0.
*            GS_FINAL-LFBNR = WA_MATDOC-LFBNR.
*           GS_FINAL-LFPOS  = WA_MATDOC-LFPOS.
*            ENDIF.


*        READ TABLE IT_t059z into wa_t059z with key WITHT = wa_LFBW-WITHT
*                                               WT_WITHCD = wa_LFBW-WT_WITHCD.
*
*        IF sy-subrc = 0.
*
**          GS_FINAL-QSCOD = WA_t059z-QSCOD.
*          GS_FINAL-QSATZ = WA_t059z-QSATZ.
*          ENDIF.
        """"""""""""""""""""""""""END CODE"""""""""""
        read table gt_ekbe  into gs_ekbe with key ebeln = gs_mkpf-ebeln
                                                  ebelp = gs_mkpf-ebelp
                                                  belnr = gs_mkpf-mblnr
*                                                  lfbnr = gs_mkpf-mblnr
                                                  gjahr = gs_mkpf-mjahr
                                                  buzei = gs_mkpf-zeile."(+) BY ABHISHEK FOR SELECTING MBLNR ITEM NO 14.01.2023
        if sy-subrc = 0.

*          IF ekbe-bewtp IN ('T'OR'Q').
          if gs_ekpo-pstyp eq '9'.
            read table it_eshl into wa_eshl with key ebeln = gs_ekbe-ebeln ebelp = gs_ekpo-ebelp.
            if sy-subrc eq 0.
              read table it_esll into wa_esll with key packno = wa_eshl-packno.
              if sy-subrc eq 0.
                read table it_esl into wa_esl with key packno = wa_esll-sub_packno.
                if sy-subrc eq 0.
                  gs_final-netpr = wa_esl-tbtwr."gs_ekpo-netpr.     " net price...
*                gs_final-grqty = WA_ESL-MENGE.
                endif.
                read table it_essr into wa_essr with key ebeln = gs_ekbe-ebeln lwert = gs_ekbe-dmbtr.
                if sy-subrc eq 0.
                  read table it_es into wa_es with key packno = wa_essr-packno.
                  if sy-subrc eq 0.
                    read table it_es1 into wa_es1 with key packno = wa_es-sub_packno.
                    if sy-subrc eq 0.
                      gs_final-grqty = wa_es1-menge.
                    endif.
                  endif.
                endif.
              endif.
            endif.

*          IF GS_EKPO-NETPR IS NOT INITIAL AND GS_FINAL-NETPR IS INITIAL.
          else.
            gs_final-netpr = gs_ekpo-netpr.
            gs_final-grqty = gs_ekbe-menge.     " GR quantity........
          endif.

          if gs_ekpo-peinh is not initial.
*            gs_final-netval = ( gs_ekpo-netpr / gs_ekpo-peinh ) * gs_ekbe-menge.  " GR net value.....
            gs_final-netval = gs_ekbe-dmbtr.
          endif.
        endif.

        read table it_mara into wa_mara with key matnr = gs_mkpf-matnr binary search.
        if sy-subrc = 0.
          gs_final-labor  =  wa_mara-labor.
          gs_final-zmatsub = wa_mara-zmatsub. "ADDED BY CHANDAN WRT NISHANT VERMA 21-01-2021
          gs_final-zeinr   = wa_mara-zeinr.   "Added by AJITH on 30.12.2025
        endif.

        read table it_t024x into wa_t024x with key labor = gs_final-labor.
        if sy-subrc = 0.
          gs_final-lbtxt  =  wa_t024x-lbtxt.
        endif.



        """"""""""""""""""""'


        data: it_lfbw1 type standard table of ty_lfbw,
              wa_lfbw1 type ty_lfbw.


        data: lv_count type int4.


        read table gt_ekko into gs_ekko with key ebeln = gs_mkpf-ebeln.
        if sy-subrc = 0.

          if it_lfbw is not initial.

            it_lfbw1[] = it_lfbw.

            delete it_lfbw1 where lifnr ne gs_ekko-lifnr.
            describe table it_lfbw1 lines lv_count.

          endif.

          if lv_count eq 1.


            if gs_ekko-bsart = 'ZSCO' or gs_ekko-bsart = 'ZTOL' or gs_ekko-bsart = 'ZTJ1'  or gs_ekko-bsart = 'ZSCT'." OR gs_ekko-bsart = 'ZSER'.
*            GS_FINAL-QSCOD = '194C'.
              read table it_t059z into wa_t059z with key witht = gs_final-witht
                                                          wt_withcd = gs_final-wt_withcd.
              " WT_WITHCD = wa_LFBW-WT_WITHCD.
              if sy-subrc = 0.
                gs_final-qscod = wa_t059z-qscod.
                gs_final-qsatz = wa_t059z-qsatz.
              endif.
              clear: sy-subrc.
            elseif gs_ekko-bsart = 'NB' or gs_ekko-bsart = 'ZNB' or gs_ekko-bsart = 'ZPRJ'.
              clear wa_t059z.
*              GS_FINAL-QSCOD = '194Q'.
              read table it_t059z into wa_t059z with key witht = wa_lfbw-witht
                                                     wt_withcd = wa_lfbw-wt_withcd.
              if sy-subrc = 0.
                gs_final-qscod = wa_t059z-qscod.
                gs_final-qsatz = wa_t059z-qsatz.
              endif.
              clear: sy-subrc.
            elseif gs_ekko-bsart = 'ZSER'.
              read table it_t059z into wa_t059z with key land1 = 'IN'  witht = gs_final-witht wt_withcd = gs_final-wt_withcd.
*              READ TABLE it_t059z INTO wa_t059z WITH KEY  land1 = 'IN' qscod = '194I'.
              if sy-subrc = 0.
                gs_final-qscod = wa_t059z-qscod.
                gs_final-qsatz = wa_t059z-qsatz.
              endif.
              clear: sy-subrc.
            endif.

          else.
            if gs_ekko-bsart = 'ZSCO' or gs_ekko-bsart = 'ZTOL' or gs_ekko-bsart = 'ZTJ1' or gs_ekko-bsart = 'ZSER' or gs_ekko-bsart = 'ZSCT'.
*            GS_FINAL-QSCOD = '194C'.

**           READ TABLE IT_LFBW1 INTO WA_LFBW1 WITH KEY BUKRS = GS_EKKO-BUKRS
**                                                     LIFNR = GS_EKKO-LIFNR.

              loop at  it_lfbw1 into wa_lfbw1 where bukrs = gs_ekko-bukrs and
                                                        lifnr = gs_ekko-lifnr.
*           IF SY-SUBRC = 0.

                read table it_t059z into wa_t059z with key witht = wa_lfbw1-witht
                                                            wt_withcd = wa_lfbw1-wt_withcd qscod = '194C'.
                " WT_WITHCD = wa_LFBW-WT_WITHCD.
*            READ TABLE IT_t059z INTO WA_t059z WITH KEY QSCOD = '194C'.
                if sy-subrc = 0.
                  gs_final-qscod = wa_t059z-qscod.
                  gs_final-qsatz = wa_t059z-qsatz.
                endif.
              endloop.
              """"""""""""""""""""""""""""""""""""""""""""''""""""""""""""""""""""""""""""""""""""NEWLY ADDED
*               ELSE.
              if gs_ekko-bsart = 'ZSER'.
                loop at  it_lfbw1 into wa_lfbw1 where bukrs = gs_ekko-bukrs and
                                                    lifnr = gs_ekko-lifnr.
                  read table it_t059z into wa_t059z with key qscod = '194I'.
                  if sy-subrc = 0.
                    gs_final-qscod = wa_t059z-qscod.
                    gs_final-qsatz = wa_t059z-qsatz.
                  endif.
                endloop.
              endif.
              """"""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
            elseif gs_ekko-bsart = 'NB' or gs_ekko-bsart = 'ZNB' or gs_ekko-bsart = 'ZPRJ'.

              loop at  it_lfbw1 into wa_lfbw1 where bukrs = gs_ekko-bukrs and
                                                   lifnr = gs_ekko-lifnr.

*              GS_FINAL-QSCOD = '194Q'.
*              READ TABLE IT_t059z into wa_t059z with key WITHT = wa_LFBW1-WITHT
*                                                     WT_WITHCD = wa_LFBW1-WT_WITHCD QSCOD = '194Q'.
                read table it_t059z into wa_t059z with key qscod = '194Q'.
                if sy-subrc = 0.
                  gs_final-qscod = wa_t059z-qscod.
                  gs_final-qsatz = wa_t059z-qsatz.
                endif.
              endloop.

              """""""""""""""""""""""""""""""""""""""


              clear: sy-subrc.

              """""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
*            ELSEIF gs_ekko-bsart = 'NB' OR gs_ekko-bsart = 'ZNB' OR gs_ekko-bsart = 'ZPRJ'.
*                 CLEAR wa_t059z.
**              GS_FINAL-QSCOD = '194Q'.
*            READ TABLE IT_t059z INTO WA_t059z WITH KEY QSCOD = '194Q'.
*                IF SY-SUBRC = 0.
*                  GS_FINAL-QSCOD = WA_t059z-QSCOD.
*                  GS_FINAL-QSATZ = WA_t059z-QSATZ.
*                  ENDIF.
*                  CLEAR: SY-SUBRC.
***              ELSEIF gs_ekko-bsart = 'ZSER'.
***                READ TABLE IT_t059z into wa_t059z with key LAND1 = 'IN'  WITHT = GS_FINAL-WITHT WT_WITHCD = GS_FINAL-WT_WITHCD.
***                IF SY-SUBRC = 0.
***                  GS_FINAL-QSCOD = WA_t059z-QSCOD.
***                  GS_FINAL-QSATZ = WA_t059z-QSATZ.
***                  ENDIF.
***              CLEAR: SY-SUBRC.
            endif.
            clear:lv_count.

          endif. """""""""""""""""""""""""""""""""""""""""""""""""
          """"""""""""""""""""""""""""""""""""""""""""""'''
*         ELSEIF
*           GS_FINAL-QSCOD = wa_t059z-qscod.
*
*
**                GS_FINAL-QSCOD = wa_t059z-qscod.
*
*
*            LOOP AT IT_LFBW INTO wa_lfbw.
*
*          READ TABLE IT_t059z into wa_t059z with key WITHT = wa_LFBW-WITHT
*                                                     WT_WITHCD = wa_LFBW-WT_WITHCD
*                                                     QSCOD = GS_FINAL-QSCOD.
*          IF SY-SUBRC EQ 0.
**               GS_FINAL-QSCOD = WA_t059z-QScod.
*               GS_FINAL-QSATZ = WA_t059z-QSATZ.
*            ENDIF.
*         ENDLOOP.
*          Endif.
*
          lv_matnr = gs_mkpf-matnr(15).
          select single brgew ntgew from mara into (lv_brgew, gs_final-ntgew) where matnr = lv_matnr.



          gs_final-gt_weight  = ( gs_final-grqty * ( lv_brgew / 1000 ) ).
          gs_final-gt_weight1  = ( gs_final-poqty * ( lv_brgew / 1000 ) ).

          clear : jsrt , jec3 , jhx3, jmop , jaop , jec1 , jsep.
          loop at  i_komv into wa_konv where kposn eq kposn.

            if wa_konv-kschl eq 'JIPC'.
              gs_final-cst = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-cst is   not initial.
                gs_final-cst = gs_final-cst / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JVRD'.
              gs_final-vat = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-vat is   not initial.
                gs_final-vat = gs_final-vat / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JSUR'.
              gs_final-sur = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-sur is   not initial.
                gs_final-sur = gs_final-sur / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JMOP'.
              gs_final-exc = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-exc is   not initial.
                jmop = gs_final-exc / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JAOP'.
              gs_final-exc = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-exc is   not initial.
                jaop = gs_final-exc / gs_ekpo-menge.
              endif.
            endif.
            if wa_konv-kschl eq 'JEC1'.
              gs_final-exc = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-exc is   not initial.
                jec1 = gs_final-exc / gs_ekpo-menge.
              endif.
            endif.
            if wa_konv-kschl eq 'JSEP'.
              gs_final-exc = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-exc is   not initial.
                jsep = gs_final-exc / gs_ekpo-menge.
              endif.
            endif.

            gs_final-exc = jmop + jaop + jec1 + jsep.

            if wa_konv-kschl eq 'JSRT'.
              gs_final-ser = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-ser is   not initial.
                jsrt = gs_final-ser / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JEC3'.
              gs_final-ser = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-ser is   not initial.
                jec3 = gs_final-ser / gs_ekpo-menge.
              endif.
            endif.

            if wa_konv-kschl eq 'JHX3'.
              gs_final-ser = ( wa_konv-kwert * gs_ekbe-menge ).
              if gs_final-ser is   not initial.
                jhx3 = gs_final-ser / gs_ekpo-menge.
              endif.
            endif.
            gs_final-ser = jsrt + jec3 + jhx3.
            clear wa_konv.

*             IF gs_final-bsart = 'ZSCO' AND gs_final-ebelp = '00020'.
**
*               gs_final-poqty = ''.
*               gs_final-pending = ''.
*               gs_final-grqty = ''.
*                ENDIF.



          endloop.
          gs_final-tot_val = gs_final-netval + gs_final-bnbtr.
          gs_final-ntgew =  gs_final-grqty * ( gs_final-ntgew / 1000 ) .
          if gs_final-mtart = 'ZRAW'.
            gs_final-ntgew = gs_final-grqty.
          endif.

          types: begin of ty_key,
                   ebeln type ebeln,
                   ebelp type ebelp,
                 end of ty_key.

          data: lt_seen_keys type hashed table of ty_key with unique key table_line,
                ls_key       type ty_key.

          ls_key-ebeln = gs_final-ebeln.
          ls_key-ebelp = gs_final-ebelp.

          read table lt_seen_keys with table key table_line = ls_key transporting no fields.
          if sy-subrc = 0.

            gs_final-poqty_disp = ''.
          else.

            insert ls_key into table lt_seen_keys.
            gs_final-poqty_disp = |{ gs_final-poqty }|.
          endif.


          if gs_final-bsart = 'ZSCO' and gs_final-knttp = 'K'.
            gs_final-poqty_disp    = ''.
            gs_final-grqty_disp    = ''.
            gs_final-pending_disp  = ''.
          else.

            if gs_final-poqty_disp is initial and sy-subrc = 0.

            elseif gs_final-poqty_disp is initial.
              gs_final-poqty_disp = |{ gs_final-poqty }|.
            endif.

            gs_final-grqty_disp    = |{ gs_final-grqty }|.
            gs_final-pending_disp  = |{ gs_final-pending }|.
          endif.


*TYPES: BEGIN OF ty_key,
*         ebeln TYPE ebeln,
*         ebelp TYPE ebelp,
*       END OF ty_key.
*
*DATA: lt_seen_keys TYPE HASHED TABLE OF ty_key WITH UNIQUE KEY table_line,
*      ls_key       TYPE ty_key.
*
*CLEAR: gs_final-poqty_disp.
*
*ls_key-ebeln = gs_final-ebeln.
*ls_key-ebelp = gs_final-ebelp.
*
*READ TABLE lt_seen_keys WITH TABLE KEY table_line = ls_key TRANSPORTING NO FIELDS.
*IF sy-subrc = 0.
*  " Duplicate found - clear display
*  gs_final-poqty_disp = ''.
*ELSE.
*  " First occurrence - keep value and add key to memory
*  INSERT ls_key INTO TABLE lt_seen_keys.
*
*  IF gs_final-bsart = 'ZSCO' AND gs_final-knttp = 'K'.
*    gs_final-poqty_disp    = ''.
*    gs_final-grqty_disp    = ''.
*    gs_final-pending_disp  = ''.
*  ELSE.
*    gs_final-poqty_disp    = |{ gs_final-poqty }|.
*    gs_final-grqty_disp    = |{ gs_final-grqty }|.
*    gs_final-pending_disp  = |{ gs_final-pending }|.
*  ENDIF.
*ENDIF.


*DATA: lt_check TYPE TABLE OF string,
*      lv_key   TYPE string.
*
*
*lv_key = |{ gs_final-ebeln }-{ gs_final-ebelp }|.
*
*READ TABLE lt_check WITH TABLE KEY table_line = lv_key TRANSPORTING NO FIELDS.
*IF sy-subrc <> 0.
*
*
*  APPEND lv_key TO lt_check.
*
*  IF gs_final-bsart = 'ZSCO' AND gs_final-knttp = 'K'.
*    gs_final-poqty_disp    = ''.
*    gs_final-grqty_disp    = ''.
*    gs_final-pending_disp  = ''.
*  ELSE.
*    gs_final-poqty_disp    = |{ gs_final-poqty }|.
*    gs_final-grqty_disp    = |{ gs_final-grqty }|.
*    gs_final-pending_disp  = |{ gs_final-pending }|.
*  ENDIF.
*
**ELSE.
**
**  gs_final-poqty_disp    = ''.
**  gs_final-grqty_disp    = ''.
***  gs_final-grqty_disp    = |{ gs_final-grqty }|.
**  gs_final-pending_disp  = |{ gs_final-pending }|.
*ENDIF.


*       IF gs_final-bsart = 'ZSCO' AND gs_final-knttp = 'K'.
*
**     gs_final-poqty_disp    = ''.
*     gs_final-grqty_disp    = ''.
*      gs_final-pending_disp  = ''.
*
*      ELSE.
*
*     gs_final-poqty_disp    = |{ gs_final-poqty }|.
*  gs_final-grqty_disp    = |{ gs_final-grqty }|.
*  gs_final-pending_disp  = |{ gs_final-pending }|.
*
*ENDIF.




          append gs_final to gt_final.
          clear: gs_final, gs_ekko, gs_ekpo, gs_mkpf, gs_makt, gs_lfa1, gs_ekbe,wa_konv,wa_lfbw,wa_t059z,wa_matdoc01, wa_ekbe23, gs_marc.
          refresh : i_komv.
        endif.
        clear: ge_mkpf.
      else.
        clear: ge_mkpf.
      endif.
    endif.

  endloop.
  sort gt_final ascending by ebeln ebelp.

  delete gt_final where netval eq 0.


  """"""""""""""""""" karthick


* DATA: lv_comp_found TYPE flag VALUE 'X'.
  data: gs_final_comp like gs_final.
  data: lv_comp_found type flag.
  clear lv_comp_found.


data: ebeln type ebeln,
      ebelp type ebelp.

LOOP AT gt_final INTO gs_final where bsart = 'ZSCO' .

  CLEAR: gs_final-comp_mat,
         gs_final-comp_desc,
         gs_final-comp_qty,
         gs_final-comp_batch.

   IF ebeln <> gs_final-ebeln.

     CLEAR: ebeln, ebelp.

   ENDIF.

     ebeln = gs_final-ebeln.

* Read matching component record
  READ TABLE gt_resb_comp INTO DATA(ls_resb_comp)
       WITH KEY ebeln = gs_final-ebeln
                ebelp = gs_final-ebelp.

  IF sy-subrc = 0 and ebeln = gs_final-ebeln and ebelp <> gs_final-ebelp .

    ebelp = gs_final-ebelp.

* For ZSCO only populate component data
*    IF gs_final-bsart = 'ZSCO'.

      gs_final-comp_mat   = ls_resb_comp-matnr.
      gs_final-comp_qty   = ls_resb_comp-bdmng.
      gs_final-comp_batch = ls_resb_comp-charg.

*    ENDIF.

  ENDIF.


  MODIFY gt_final FROM gs_final.

ENDLOOP.


endform.                    " PROCESS_DATA
*&---------------------------------------------------------------------*
*&      Form  DISPLAY_DATA
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form display_data .

  perform field_catlog.
  perform build_layout.
  perform alv_event.
  perform alv_display.
endform.                    " DISPLAY_DATA
*&---------------------------------------------------------------------*
*&      Form  FIELD_CATLOG
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form field_catlog .

  perform build_fieldcatlog using : 'MBLNR'  'GT_FINAL'  'Mat. Doc. No.' 12,
*                                    'BELNR'  'GT_FINAL'  'Miro Invoice' 18,              "MONIKA 23/07/2019
*                                      'BELNR'  'GT_FINAL'  'Miro Invoice' 18,       """""""ADDED BY VISHALA ON 02-04-2025"""""""'
                                    'BELNR23'  'GT_FINAL'  'Miro Invoice' 18,  """"""""""VISHALA"""""""""""
                                    'EBELN'  'GT_FINAL'  'PO No.'  10,
                                    'BSART'  'GT_FINAL'  'Purchase Doc Type' 10,
                                    'EBELP'  'GT_FINAL'  'Item' 5,
                                    'LIFNR'  'GT_FINAL'  'Vendor' 10 ,
                                    'NAME1'  'GT_FINAL'  'Vendor name'  25,
                                    'MATNR'  'GT_FINAL'  'Material' 20,
                                    'MAKTX'  'GT_FINAL'  'Material Desc.' 40,
                                    'STEUC'  'GT_FINAL'  'HSN Code' 16,          " HSN Code - MARC-STEUC
                                    'MATKL'  'GT_FINAL'  'Mat. Group' 10,
                                    'ZMATSUB' 'GT_FINAL' 'Mat. Sup Group' 15,   "ADDED BY CHANDAN WRT NISHANT VERMA 21-01-2021
                                    'ZEINR'   'GT_FINAL'  'Segment' 10,
                                    'MTART'  'GT_FINAL'  'Mat. type' 5,
                                    'WERKS'  'GT_FINAL'  'Plant'  5,
                                    'LBTXT'  'GT_FINAL'  'Operation' 40,
                                    'WAERS'  'GT_FINAL'  'Currency'  5,
                                    'PODAT'  'GT_FINAL'  'PO Date'  10,
                                    'POQTY_DISP'  'GT_FINAL'  'PO Qty'  15,
                                    'MEINS'  'GT_FINAL'  'UNIT'   5,
                                    'GT_WEIGHT1'  'GT_FINAL'  'Gross WT PO' 15,
                                    'EINDT'    'GT_FINAL'    'Delivery Date'  20,
                                    'NETPR'  'GT_FINAL'  'Net Price'  15,
                                    'GRDAT'  'GT_FINAL'  'Post.Date' 10,
                                    'BLDAT'  'GT_FINAL'  'Doc. Date' 10,
                                    'GRQTY_DISP'  'GT_FINAL'  'GR Qty' 15,
                                    'NTGEW'  'GT_FINAL'  'GR NET WT' 15,
                                    'NETVAL' 'GT_FINAL'  'GR Netvalue'  15,
                                    'BNBTR'  'GT_FINAL'  'Delivery costs'  15,
                                    'TOT_VAL' 'GT_FINAL'  'Total Value'  15,
                                    'GT_WEIGHT'  'GT_FINAL'  'Gross WT GR' 15,
                                    'PENDING_DISP'  'GT_FINAL'  'Quality Pend.' 15,
                                    'CST'  'GT_FINAL'  'CST' 15,
                                    'VAT'  'GT_FINAL'  'VAT' 15,
                                    'SUR'  'GT_FINAL'  'Surcharge VAT' 15,
                                    'EXC'  'GT_FINAL'  'Excise' 15,
                                    'SER'  'GT_FINAL'  'Service Tax' 15,
                                    'CHARG'  'GT_FINAL'  'MRN No'  12,
                                    'AUFNR'  'GT_FINAL'  'Order No'  12,
                                    'ABLAD'  'GT_FINAL'  'Heat No' 12,
                                    'ZMILL_NAME' 'GT_FINAL' 'Mill Name' 15,      " Added By Ramamohan on 30.08.2023.
                                    'ZMILL_COUNTRY' 'GT_FINAL' 'Mill Country' 15, " Added By Ramamohan on 30.08.2023.
                                    'ZMILL_MELT_POUR' 'GT_FINAL' 'Country of melt/Pour' 30,
                                    'Z_COMPLIANCE' 'GT_FINAL' 'Compliance' 17,
                                    'SGTXT'  'GT_FINAL'  'WH LOC'  20, "Added by Raghavesh 041220 wrt Nishant Verma
                                    'VDATUM' 'GT_FINAL' 'Inspection Date.'   15,  " Added By Ramamohan 01.09.2023.
                                    'XBLNR'  'GT_FINAL'  'Vendor Bill No.' 15,
                                    'XBLNR1'  'GT_FINAL'  'Migo inv. No.' 15,    " added  by monika 05/09/2019
                                    'BLDAT'  'GT_FINAL'  'Vendor Bill Date' 15,
                                    'ZZPO_LOGICS'  'GT_FINAL'  'PO Logics' 15,
                                    'ZZCBM'  'GT_FINAL'  'CBM'15,                     "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
                                    'ZZGROSS_WEIGHT'  'GT_FINAL'  'Gross Weight'15,   "ADDED BY RAGHAVESH ON 20082021 WRT NISHANT VERMA
                                    'TEXT1'   'GT_FINAL'  'Refrence Invoice No' 15,
                                    'QSCOD'  'GT_FINAL'   'Withholding tax type' 15,
                                    'QSATZ'  'GT_FINAL'    'Withholding tax rate' 15,
                                    'PRUEFLOS' 'gt_final' 'Inspection Lot' 15,


                                     'COMP_MAT'  'GT_FINAL'  'Component Material' 18,
                                  'COMP_QTY'  'GT_FINAL'  'Comp. Qty' 15,
                                  'COMP_BATCH' 'GT_FINAL' 'Comp. Batch' 12.





endform.                    " FIELD_CATLOG
*&---------------------------------------------------------------------*
*&      Form  BUILD_LAYOUT
*&---------------------------------------------------------------------*
*       textI
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form build_layout .
  gs_layout-colwidth_optimize = 'X'.
  gs_layout-zebra = 'X'.
  gs_layout-box_fieldname = 'SEL'.

  gs_sort-fieldname = 'EBELN'.
  gs_sort-tabname = 'GT_FINAL'.
  gs_sort-up = 'X'.
  gs_sort-group = 'X'.
  append gs_sort to gt_sort.
  clear: gs_sort.

endform.                    " BUILD_LAYOUT
*&---------------------------------------------------------------------*
*&      Form  ALV_EVENT
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*
form alv_event .

endform.                    " ALV_EVENT
*&---------------------------------------------------------------------*
*&      Form  ALV_DISPLAY
*&---------------------------------------------------------------------*
*       text
*----------------------------------------------------------------------*
*  -->  p1        text
*  <--  p2        text
*----------------------------------------------------------------------*

FORM alv_display.

  DATA: ls_variant TYPE disvariant.

  CLEAR ls_variant.
  ls_variant-report = sy-repid.
*
  CALL FUNCTION 'REUSE_ALV_GRID_DISPLAY'
    EXPORTING
      i_callback_program = sy-repid
      i_save             = 'A'
      is_variant         = ls_variant
      is_layout          = gs_layout
      it_fieldcat        = gt_fieldcat
      it_sort            = gt_sort
    TABLES
      t_outtab           = gt_final
    EXCEPTIONS
      program_error      = 1
      OTHERS             = 2.

  IF sy-subrc <> 0.
    MESSAGE 'Error displaying ALV report'
      TYPE 'S' DISPLAY LIKE 'E'.
  ENDIF.

ENDFORM.


*------------------------------------------------------------ new code cl_salv ------------------------------------------------------

*FORM alv_display.
*  CALL SCREEN 1001.
*ENDFORM.

MODULE status_1001 OUTPUT.
  SET PF-STATUS 'ZGR_LAYOUT'.               "'STATUS_1001'.
*  SET PF-STATUS 'STATUS_1001'.               "'STATUS_1001'.
  SET TITLEBAR 'TITLE_1001'.
  IF go_grid IS INITIAL.
    PERFORM create_grid.
  ENDIF.
ENDMODULE.

MODULE user_command_1001 INPUT.
  CASE sy-ucomm.
    WHEN '&F03' OR '&F15' OR '&F12'.
      IF go_grid IS NOT INITIAL.
        go_grid->free( ).
        go_dock->free( ).
        CLEAR: go_grid, go_dock.
      ENDIF.
      LEAVE TO SCREEN 0.
  ENDCASE.
ENDMODULE.

FORM create_grid.
*  DATA: lt_fcat    TYPE lvc_t_fcat,
*        lt_sort    TYPE lvc_t_sort,
*        ls_layout  TYPE lvc_s_layo,
*        ls_variant TYPE disvariant.
*
*  CALL FUNCTION 'LVC_TRANSFER_FROM_SLIS'
*    EXPORTING
*      it_fieldcat_alv = gt_fieldcat
*      it_sort_alv     = gt_sort
*      is_layout_alv   = gs_layout
*    IMPORTING
*      et_fieldcat_lvc = lt_fcat
*      et_sort_lvc     = lt_sort
*      es_layout_lvc   = ls_layout
*    TABLES
*      it_data         = gt_final
*    EXCEPTIONS
*      it_data_missing = 1
*      OTHERS          = 2.
*
*  ls_layout-sel_mode = 'A'.
*
*  CREATE OBJECT go_dock
*    EXPORTING
*      repid     = sy-repid
*      dynnr     = '1001'
*      extension = 2000.
*
*  CREATE OBJECT go_grid
*    EXPORTING
*      i_parent = go_dock.
*
*  ls_variant-report   = sy-repid.
*  ls_variant-username = sy-uname.
*
*  go_grid->set_table_for_first_display(
*    EXPORTING
*      is_layout       = ls_layout
*      is_variant      = ls_variant
*      i_save          = 'A'
*    CHANGING
*      it_outtab       = gt_final[]
*      it_fieldcatalog = lt_fcat
*      it_sort         = lt_sort ).
ENDFORM.
*
*
*
*
*
*
**---------------------------------------------------------- end new code --------------------------------------------------------------
*
*
**&---------------------------------------------------------------------*
**&      Form  BUILD_FIELDCATLOG
**&---------------------------------------------------------------------*
**       text
**----------------------------------------------------------------------*
**      -->P_0441   text
**      -->P_0442   text
**      -->P_0443   text
**      -->P_10     text
**----------------------------------------------------------------------*
form build_fieldcatlog  using  value(p_fname)
                               value(p_tabname)
                               value(p_ftext)
                               value(p_flen).

  gs_fieldcat-fieldname   =  p_fname.
  gs_fieldcat-tabname     =  p_tabname.
  gs_fieldcat-seltext_l   =  p_ftext.
  gs_fieldcat-outputlen   =  p_flen.


  if p_fname = 'POQTY' or p_fname = 'GRQTY' or p_fname = 'NETVAL'.
    gs_fieldcat-do_sum = 'X'.
  endif.

*  IF p_fname = 'POQTY' OR p_fname = 'GRQTY' OR p_fname = 'PENDING'.
*     gs_fieldcat-no_zero = 'X'.
*  ENDIF.


  append gs_fieldcat to gt_fieldcat.
  clear: gs_fieldcat.
endform.                    " BUILD_FIELDCATLOG


form matsub changing cv_aufnr type mara-zmatsub.

  select matsupgroup,
         matsupgtext from zmat_supgroup into table @data(o_values).

  if sy-subrc ne 0.
    return.
  endif.

  call function 'F4IF_INT_TABLE_VALUE_REQUEST'
    exporting
      retfield        = 'MATSUPGROUP'    " Name of field in VALUE_TAB
      value_org       = 'S'        " Value return: C: cell by cell, S: structured
    tables
      value_tab       = o_values  " Table of values: entries cell by cell
      return_tab      = lt_return  " Return the selected value
    exceptions
      parameter_error = 1          " Incorrect parameter
      no_values_found = 2          " No values found
      others          = 3.

  if sy-subrc ne 0.
    return.
  endif.

  read table lt_return into data(ls_return) index 1.
  cv_aufnr = ls_return-fieldval.

endform.
*&---------------------------------------------------------------------*
*& Form BSARTCAT
*&---------------------------------------------------------------------*
*& text
*&---------------------------------------------------------------------*
*&      <-- S_BSART_LOW
*&---------------------------------------------------------------------*
form bsartcat changing p_s_bsart-low.


  select bsart,
         bstyp from ekko into table @data(o_values) where bstyp = 'F'.
  sort o_values ascending by bsart.
  delete adjacent duplicates from o_values comparing bsart bstyp.
  if sy-subrc ne 0.
    return.
  endif.

  call function 'F4IF_INT_TABLE_VALUE_REQUEST'
    exporting
      retfield        = 'BSART'    " Name of field in VALUE_TAB
      value_org       = 'S'        " Value return: C: cell by cell, S: structured
    tables
      value_tab       = o_values  " Table of values: entries cell by cell
      return_tab      = lt_return  " Return the selected value
    exceptions
      parameter_error = 1          " Incorrect parameter
      no_values_found = 2          " No values found
      others          = 3.

  if sy-subrc ne 0.
    return.
  endif.

  read table lt_return into data(ls_return) index 1.
*  CV_AUFNR = LS_RETURN-FIELDVAL.
endform.